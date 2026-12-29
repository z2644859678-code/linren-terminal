package com.linren.terminal

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.graphics.BitmapFactory
import android.net.ConnectivityManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.util.Log
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

/** 前台服务：首启释放资产并执行 Husk 安装与联网初始化，随后看护 guest 内的 linren-agent。 */
class BootstrapService : Service() {
    companion object {
        private const val TAG = "LinRenBoot"
        private const val CHANNEL = "linren_runtime"
        private const val NOTIFY_ID = 1001
        const val ACTION_STATE = "com.linren.terminal.BOOT_STATE"
        const val EXTRA_READY = "ready"
        const val EXTRA_MESSAGE = "message"
        // G：首启块状进度协议。progress 为 0-100；-1 表示无精确百分比的不确定态（转圈+流动块）
        const val EXTRA_PROGRESS = "progress"
        const val EXTRA_PROGRESS_LABEL = "progress_label"
        private const val PORT = 8765
        private const val MAX_RESTART_FAILURES = 5

        fun start(ctx: Context) {
            val intent = Intent(ctx, BootstrapService::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                ctx.startForegroundService(intent)
            } else {
                ctx.startService(intent)
            }
        }

        fun agentAlive(port: Int = PORT): Boolean = try {
            val conn = URL("http://127.0.0.1:$port/api/status").openConnection() as HttpURLConnection
            conn.connectTimeout = 1200
            conn.readTimeout = 1200
            conn.requestMethod = "GET"
            conn.responseCode == 200
        } catch (_: Exception) {
            false
        }

        /** 后台任务运行/结束时刷新同一前台通知文案（不改变前台服务状态）。 */
        fun updateNotification(ctx: Context, text: String) {
            try {
                val nm = ctx.getSystemService(NotificationManager::class.java)
                nm?.notify(NOTIFY_ID, buildNotification(ctx, text))
            } catch (_: Exception) {
            }
        }

        private fun buildNotification(ctx: Context, text: String): Notification {
            val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                Notification.Builder(ctx, CHANNEL)
            } else {
                @Suppress("DEPRECATION")
                Notification.Builder(ctx)
            }
            return builder
                .setSmallIcon(R.drawable.ic_stat_linren)
                .setLargeIcon(BitmapFactory.decodeResource(ctx.resources, R.drawable.ic_notify_avatar))
                .setContentTitle("LinRen 终端")
                .setContentText(text)
                .setOngoing(true)
                .build()
        }
    }

    private val worker = Executors.newSingleThreadExecutor()
    private val handler = Handler(Looper.getMainLooper())
    @Volatile private var initialized = false
    private val booting = java.util.concurrent.atomic.AtomicBoolean(false)
    private val restarting = java.util.concurrent.atomic.AtomicBoolean(false)
    // 重启退避与上限：agent 起不来时不再每轮无休止拉起 loader / nr-init 信号处理器
    private var restartFailures = 0
    private var lastRestartAt = 0L
    private var watchStartedAt = 0L
    private val watcher = object : Runnable {
        override fun run() {
            handler.removeCallbacks(this)
            val now = System.currentTimeMillis()
            // 首启降级后后台 P3（总预算最长 360 秒）仍可能补完 agent 并写 state=ready：
            // 400 秒内按 2 秒快轮询，安装一完成界面就能立即切到可用状态
            val quickPoll = !initialized && watchStartedAt > 0 && now - watchStartedAt < 400_000L
            val delay = when {
                initialized -> 15_000L
                quickPoll -> 2_000L
                else -> 15_000L
            }
            handler.postDelayed(this, delay)
            // agentAlive() 走 HTTP，不能放在主线程（会抛 NetworkOnMainThreadException）
            worker.execute { checkAndRestart() }
        }
    }

    private fun currentPort(): Int = try {
        val f = File(filesDir, "linren/port")
        if (f.exists()) f.readText().trim().toIntOrNull() ?: PORT else PORT
    } catch (_: Exception) {
        PORT
    }

    /** start-agent.sh 退出后 agent 可能仍在绑定端口：在 worker 线程轮询等待就绪。 */
    private fun awaitAgent(port: Int, timeoutMs: Long): Boolean {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            if (agentAlive(port)) return true
            try {
                Thread.sleep(500)
            } catch (_: InterruptedException) {
                return false
            }
        }
        return agentAlive(port)
    }

    private fun checkAndRestart() {
        val state = File(filesDir, "linren/state")
        val stateText = try {
            if (state.exists()) state.readText().trim() else ""
        } catch (_: Exception) {
            ""
        }
        val isReady = stateText == "ready"
        val alive = agentAlive(currentPort())
        if (!initialized) {
            // 首启可能先以降级/失败返回，后台 P3 + post-net-bootstrap 完成后会写入 state=ready；
            // 这里发现就绪后立即通知界面，无需用户手动重连。
            if (isReady && alive) {
                Log.i(TAG, "async terminal ready, notifying UI")
                initialized = true
                restartFailures = 0
                broadcast(true, "本地终端已就绪")
            }
            try { PermissionProbeHelper.pollProbeRequests(this, filesDir) } catch (_: Exception) {}
            return
        }
        if (isReady && !alive) {
            val now = System.currentTimeMillis()
            if (now - lastRestartAt < 5_000L) return
            if (restartFailures >= MAX_RESTART_FAILURES) {
                // 达到上限后停止自动重启，避免 agent 永久不可用时循环重建 loader/nr-init
                Log.w(TAG, "agent restart limit reached ($MAX_RESTART_FAILURES), stop loop")
                initialized = false
                watchStartedAt = System.currentTimeMillis()
                broadcast(false, "本地服务多次重启失败，请点击重新连接")
                return
            }
            lastRestartAt = now
            if (restarting.compareAndSet(false, true)) {
                Log.w(TAG, "agent down, restarting (${restartFailures + 1}/$MAX_RESTART_FAILURES)")
                try {
                    val ok = runScript("start-agent.sh", LinuxAssets.loaderPath(this)) &&
                        awaitAgent(currentPort(), 4_000)
                    if (ok) {
                        restartFailures = 0
                    } else {
                        restartFailures++
                        Log.w(TAG, "agent restart failed ($restartFailures/$MAX_RESTART_FAILURES)")
                    }
                } finally {
                    restarting.set(false)
                }
            }
        } else if (isReady && alive) {
            restartFailures = 0
        }
        // 插件权限链路探测：处理 guest 侧 probe_requests（不转发权限句柄）
        try { PermissionProbeHelper.pollProbeRequests(this, filesDir) } catch (_: Exception) {}
    }

    override fun onCreate() {
        super.onCreate()
        createChannel()
        startForeground(NOTIFY_ID, notification("正在初始化本地 Linux 终端…"))
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // 多次 start 会排队重跑整个初始化：加互斥，同一时刻只允许一个引导流程
        if (!booting.compareAndSet(false, true)) return START_STICKY
        worker.execute {
            restartFailures = 0
            lastRestartAt = 0L
            watchStartedAt = System.currentTimeMillis()
            val loader = LinuxAssets.loaderPath(this)
            Log.i(TAG, "LinRen ${BuildConfig.VERSION_NAME}(${BuildConfig.VERSION_CODE}) 引导开始; " +
                "Android ${Build.VERSION.RELEASE} SDK ${Build.VERSION.SDK_INT}; " +
                "设备 ${Build.MANUFACTURER} ${Build.MODEL}")
            Log.i(TAG, "loader=$loader sha256=${sha256(loader)} exec=${File(loader).canExecute()}")
            try {
                // G：释放内置运行时阶段无精确百分比，发不确定进度（界面转圈+流动块），不伪造数值
                val files = LinuxAssets.ensureExtracted(this) {
                    notify(it)
                    broadcastProgress(-1, it)
                }
                val state = File(files, "linren/state")
                val firstBoot = File(files, "linren/guest/first-boot.sh")
                firstBoot.setExecutable(true, false)

                // 覆盖安装后 guest 内 agent 被同步为新代码：停掉旧进程并用新代码重新拉起，
                // 否则旧进程继续响应 /api/profile/*（缺 linren_profile.py 时报 module missing 或输出旧数据）
                val resync = File(files, "linren/agent.resync")
                if (resync.exists() && state.exists() && state.readText().trim() == "ready") {
                    notify("更新本地代理程序并重启…")
                    stopRunningAgent(files)
                    val restarted = startAgentWithFastNotify(loader, 20_000)
                    Log.i(TAG, "guest agent resync restarted=$restarted")
                    if (restarted) {
                        resync.delete()
                        broadcast(true, "本地终端已就绪")
                        initialized = true
                    }
                } else if (resync.exists()) {
                    resync.delete()
                }

                val stateReady = state.exists() && state.readText().trim() == "ready"
                when {
                    !stateReady -> {
                        notify("正在安装 Ubuntu 24.04 与联网组件（首次约需数分钟）…")
                        val ok = runScript("first-boot.sh", BuildConfig.VERSION_NAME, loader)
                        broadcast(ok, if (ok) "本地终端已就绪" else "初始化失败，请查看启动日志")
                        initialized = ok
                    }
                    !agentAlive(currentPort()) -> {
                        // 已完成首启但 agent 当前无应答（重启手机 / 进程被回收 / 异常退出）：
                        // 先走 start-agent.sh 快速路径，并在脚本运行期间每 300ms 探测 agent：
                        // 一旦 /api/status 应答立即放行界面，不等整段脚本退出（旧逻辑少说多等数秒）。
                        notify("正在启动本地终端服务…")
                        var ok = startAgentWithFastNotify(loader, 25_000)
                        if (!ok) {
                            notify("本地服务启动异常，正在修复运行环境…")
                            ok = runScript("first-boot.sh", BuildConfig.VERSION_NAME, loader)
                        }
                        broadcast(ok, if (ok) "本地终端已就绪" else "初始化失败，请查看启动日志")
                        initialized = ok
                    }
                    else -> {
                        broadcast(true, "本地终端已就绪")
                        initialized = true
                    }
                }
                // 初始化成功按 15s 看护；首启降级/失败时先按 2s 快轮询最多 400s，
                // 以便后台 P3 + post-net-bootstrap 补完 agent 后立即通知界面（不再阻塞 UI）。
                handler.removeCallbacks(watcher)
                handler.postDelayed(watcher, if (initialized) 15_000L else 2_000L)
            } catch (e: Exception) {
                Log.e(TAG, "bootstrap failed", e)
                broadcast(false, "初始化异常：${e.message}")
            } finally {
                booting.set(false)
            }
        }
        return START_STICKY
    }

    /** 停掉 guest 内旧 agent 进程并清理 pid 文件，随后由 start-agent.sh 按新代码拉起。 */
    private fun stopRunningAgent(files: File) {
        val pidFiles = listOf(File(files, "linren/agent.pid"), File(files, "root/run/linren-agent.pid"))
        for (pf in pidFiles) {
            try {
                val pid = pf.readText().trim().toIntOrNull()
                if (pid != null && pid > 0) {
                    try { android.os.Process.sendSignal(pid, 9) } catch (_: Exception) {}
                    try {
                        ProcessBuilder("/system/bin/kill", "-9", pid.toString())
                            .redirectErrorStream(true).start().waitFor()
                    } catch (_: Exception) {}
                }
            } catch (_: Exception) {
            }
            pf.delete()
        }
        try { Thread.sleep(400) } catch (_: InterruptedException) {}
    }

    /** 读取当前活动网络的宿主 DNS（Android 10+ net.dns1 常为空，getprop 取不到）。 */
    private fun hostDnsList(): String = try {
        val cm = getSystemService(ConnectivityManager::class.java)
        val lp = cm?.getLinkProperties(cm.activeNetwork)
        lp?.dnsServers?.mapNotNull { it.hostAddress }
            ?.filter { it.isNotBlank() && !it.contains('%') }
            ?.distinct()
            ?.joinToString(" ") ?: ""
    } catch (_: Exception) {
        ""
    }

    private fun spawnScript(name: String, vararg extra: String): Process? {
        val files = filesDir
        val script = File(files, "linren/guest/$name")
        if (!script.exists()) {
            Log.e(TAG, "missing script: ${script.absolutePath}")
            return null
        }
        return try {
            val cmd = mutableListOf("/system/bin/sh", script.absolutePath, files.absolutePath)
            cmd.addAll(extra)
            val pb = ProcessBuilder(cmd)
            pb.directory(files)
            pb.redirectErrorStream(true)
            // 宿主系统 DNS 优先：通过环境变量传给 first-boot.sh / install-husk.sh
            val dns = hostDnsList()
            if (dns.isNotEmpty()) pb.environment()["LINREN_HOST_DNS"] = dns
            pb.start()
        } catch (e: Exception) {
            Log.e(TAG, "spawn $name failed", e)
            null
        }
    }

    /** 逐行流式读脚本输出：安装 rootfs/apt 可能耗时数分钟，必须边跑边写 logcat/进度。 */
    private fun drainScript(proc: Process, name: String) {
        try {
            proc.inputStream.bufferedReader().use { reader ->
                while (true) {
                    val line = reader.readLine() ?: break
                    // G：解析 guest 脚本真实打点「@@PROGRESS <0-100> <中文标签>」，原样日志仍写 logcat
                    if (line.startsWith("@@PROGRESS ")) {
                        val payload = line.removePrefix("@@PROGRESS ").trim()
                        val parts = payload.split(" ", limit = 2)
                        val pct = parts.getOrNull(0)?.toIntOrNull()
                        if (pct != null) {
                            val label = parts.getOrNull(1) ?: ""
                            broadcastProgress(pct.coerceIn(0, 100), label)
                        }
                    }
                    if (line.isNotEmpty()) Log.i(TAG, line)
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "drain $name failed: ${e.message}")
        }
    }

    private fun runScript(name: String, vararg extra: String): Boolean {
        val proc = spawnScript(name, *extra) ?: return false
        return try {
            drainScript(proc, name)
            val rc = proc.waitFor()
            Log.i(TAG, "$name rc=$rc")
            rc == 0
        } catch (e: Exception) {
            Log.e(TAG, "run $name failed", e)
            false
        }
    }

    /**
     * 启动 agent 并在其监听就绪的第一时间返回（不等 start-agent.sh 整个脚本退出）。
     * 脚本输出在后台线程继续排空；只要 /api/status 应答（8765 或回退端口 8766）即算成功。
     */
    private fun startAgentWithFastNotify(loader: String, timeoutMs: Long): Boolean {
        val proc = spawnScript("start-agent.sh", loader) ?: return false
        Thread({
            drainScript(proc, "start-agent.sh")
            Log.i(TAG, "start-agent.sh rc=${runCatching { proc.waitFor() }.getOrDefault(-1)}")
        }, "linren-start-agent").apply { isDaemon = true; start() }
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            if (agentAlive(currentPort())) return true
            if (!proc.isAlive) {
                // 脚本已退出：再探一次（端口可能刚绑定完）
                try { Thread.sleep(120) } catch (_: InterruptedException) { return false }
                if (agentAlive(currentPort())) return true
                return false
            }
            try {
                Thread.sleep(300)
            } catch (_: InterruptedException) {
                return false
            }
        }
        return agentAlive(currentPort())
    }

    private fun sha256(path: String): String = try {
        val md = java.security.MessageDigest.getInstance("SHA-256")
        File(path).inputStream().use { input ->
            val buf = ByteArray(64 * 1024)
            while (true) {
                val n = input.read(buf)
                if (n < 0) break
                md.update(buf, 0, n)
            }
        }
        md.digest().joinToString("") { "%02x".format(it) }
    } catch (e: Exception) {
        "err:${e.message}"
    }

    private fun broadcast(ready: Boolean, message: String) {
        sendBroadcast(Intent(ACTION_STATE).apply {
            putExtra(EXTRA_READY, ready)
            putExtra(EXTRA_MESSAGE, message)
            setPackage(packageName)
        })
        notify(message)
    }

    /** G：仅更新首启进度 UI，不改变 ready 语义，也不额外发通知。 */
    private fun broadcastProgress(progress: Int, label: String) {
        try {
            sendBroadcast(Intent(ACTION_STATE).apply {
                putExtra(EXTRA_READY, false)
                putExtra(EXTRA_PROGRESS, progress)
                putExtra(EXTRA_PROGRESS_LABEL, label)
                setPackage(packageName)
            })
        } catch (_: Exception) {}
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(CHANNEL, "本地 Linux 运行时", NotificationManager.IMPORTANCE_LOW)
            val nm = getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(ch)
        }
    }

    private fun notification(text: String): Notification = buildNotification(this, text)

    private fun notify(text: String) {
        val nm = getSystemService(NotificationManager::class.java)
        nm.notify(NOTIFY_ID, notification(text))
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        handler.removeCallbacks(watcher)
        worker.shutdownNow()
        super.onDestroy()
    }
}

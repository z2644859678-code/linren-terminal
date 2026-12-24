package com.linren.terminal

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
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
        private const val PORT = 8765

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
            conn.connectTimeout = 800
            conn.readTimeout = 800
            conn.requestMethod = "GET"
            conn.responseCode == 200
        } catch (_: Exception) {
            false
        }
    }

    private val worker = Executors.newSingleThreadExecutor()
    private val handler = Handler(Looper.getMainLooper())
    @Volatile private var initialized = false
    private val booting = java.util.concurrent.atomic.AtomicBoolean(false)
    private val restarting = java.util.concurrent.atomic.AtomicBoolean(false)
    private val watcher = object : Runnable {
        override fun run() {
            handler.removeCallbacks(this)
            handler.postDelayed(this, 15_000)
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

    private fun checkAndRestart() {
        val state = File(filesDir, "linren/state")
        val isReady = initialized && state.exists() && state.readText().trim() == "ready"
        if (isReady && !agentAlive(currentPort()) && restarting.compareAndSet(false, true)) {
            Log.w(TAG, "agent down, restarting")
            try { runScript("start-agent.sh", LinuxAssets.loaderPath(this)) } finally { restarting.set(false) }
        }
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
            val loader = LinuxAssets.loaderPath(this)
            Log.i(TAG, "LinRen ${BuildConfig.VERSION_NAME}(${BuildConfig.VERSION_CODE}) 引导开始; " +
                "Android ${Build.VERSION.RELEASE} SDK ${Build.VERSION.SDK_INT}; " +
                "设备 ${Build.MANUFACTURER} ${Build.MODEL}")
            Log.i(TAG, "loader=$loader sha256=${sha256(loader)} exec=${File(loader).canExecute()}")
            try {
                val files = LinuxAssets.ensureExtracted(this) { notify(it) }
                val state = File(files, "linren/state")
                val firstBoot = File(files, "linren/guest/first-boot.sh")
                firstBoot.setExecutable(true, false)

                if (!state.exists() || state.readText().trim() != "ready" || !agentAlive(currentPort())) {
                    notify("正在安装 Ubuntu 24.04 与联网组件（首次约需数分钟）…")
                    val ok = runScript("first-boot.sh", BuildConfig.VERSION_NAME, loader)
                    broadcast(ok, if (ok) "本地终端已就绪" else "初始化失败，请查看启动日志")
                    initialized = ok
                } else {
                    broadcast(true, "本地终端已就绪")
                    initialized = true
                }
                // 只有初始化成功才需要看护 agent；失败时不要反复重启
                if (initialized) {
                    handler.removeCallbacks(watcher)
                    handler.postDelayed(watcher, 15_000)
                }
            } catch (e: Exception) {
                Log.e(TAG, "bootstrap failed", e)
                broadcast(false, "初始化异常：${e.message}")
            } finally {
                booting.set(false)
            }
        }
        return START_STICKY
    }

    private fun runScript(name: String, vararg extra: String): Boolean {
        val files = filesDir
        val script = File(files, "linren/guest/$name")
        if (!script.exists()) {
            Log.e(TAG, "missing script: ${script.absolutePath}")
            return false
        }
        return try {
            val cmd = mutableListOf("/system/bin/sh", script.absolutePath, files.absolutePath)
            cmd.addAll(extra)
            val pb = ProcessBuilder(cmd)
            pb.directory(files)
            pb.redirectErrorStream(true)
            val proc = pb.start()
            // 必须逐行流式写日志：安装 rootfs/apt 可能耗时数分钟，
            // 若等进程结束再 readText()，logcat 里在这段时间内什么都看不到。
            proc.inputStream.bufferedReader().use { reader ->
                while (true) {
                    val line = reader.readLine() ?: break
                    if (line.isNotEmpty()) Log.i(TAG, line)
                }
            }
            val rc = proc.waitFor()
            Log.i(TAG, "$name rc=$rc")
            rc == 0
        } catch (e: Exception) {
            Log.e(TAG, "run $name failed", e)
            false
        }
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

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(CHANNEL, "本地 Linux 运行时", NotificationManager.IMPORTANCE_LOW)
            val nm = getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(ch)
        }
    }

    private fun notification(text: String): Notification {
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }
        return builder
            .setSmallIcon(R.drawable.ic_stat_terminal)
            .setContentTitle("LinRen 终端")
            .setContentText(text)
            .setOngoing(true)
            .build()
    }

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

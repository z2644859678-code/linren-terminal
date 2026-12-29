package com.linren.terminal

import android.content.Context
import android.util.Log
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.atomic.AtomicBoolean

/**
 * 终端侧「手动重置」唯一入口（宿主）。
 *
 * 铁律：
 * - 不注册任何 HTTP / agent API；AI、插件、桥接层均不可调用。
 * - 仅由原生设置页「重置环境」经 MainActivity.requestManualReset 触发，或终端侧调试调用。
 * - 不自动触发：无空间不足、无异常退出、无定时逻辑。
 */
object ManualResetHelper {
    private const val TAG = "LinRenManualReset"
    private val running = AtomicBoolean(false)

    data class LastReset(
        val time: String?,
        val result: String?,
        val cleared: String?,
        val failed: String?,
        val logTail: String?
    )

    /** 读取上次重置摘要（设置页展示）。 */
    fun readLastReset(ctx: Context): LastReset {
        val files = ctx.filesDir
        val last = File(files, "linren/reset/reset.last")
        val log = File(files, "linren/reset/reset.log")
        var time: String? = null
        var result: String? = null
        var cleared: String? = null
        var failed: String? = null
        if (last.isFile) {
            last.readLines().forEach { line ->
                when {
                    line.startsWith("time=") -> time = line.removePrefix("time=")
                    line.startsWith("result=") -> result = line.removePrefix("result=")
                    line.startsWith("cleared=") -> cleared = line.removePrefix("cleared=")
                    line.startsWith("failed=") -> failed = line.removePrefix("failed=")
                }
            }
        }
        val tail = if (log.isFile) {
            val lines = log.readLines()
            lines.takeLast(40).joinToString("\n")
        } else null
        return LastReset(time, result, cleared, failed, tail)
    }

    /**
     * 执行一次手动重置：清临时区 → 由调用方负责进程重启。
     * @return true 脚本成功（或可接受的 partial）；false 失败
     */
    fun performReset(ctx: Context): Boolean {
        if (!running.compareAndSet(false, true)) {
            Log.w(TAG, "reset already running")
            return false
        }
        return try {
            val files = ctx.filesDir
            ensurePartitionDirs(files)

            // 1) 运行终端侧重置脚本（只清临时区）
            val script = resolveScript(files)
            val ok = if (script != null && script.canExecute()) {
                runScript(script, files.absolutePath)
            } else {
                Log.w(TAG, "manual-reset.sh missing, fallback in-process wipe")
                fallbackWipe(files)
            }

            // 2) 应用 cache 目录（临时区）；三期已移除 WebView，无需再清 WebView 运行态
            try {
                ctx.cacheDir?.deleteRecursively()
                ctx.cacheDir?.mkdirs()
                ctx.codeCacheDir?.deleteRecursively()
                ctx.codeCacheDir?.mkdirs()
            } catch (e: Exception) {
                Log.w(TAG, "app cache clear: ${e.message}")
            }

            appendHostLog(files, "host_reset_done ok=$ok")
            ok
        } finally {
            running.set(false)
        }
    }

    /** 进程级重启（终端侧执行，不经 AI）。 */
    fun restartApp(ctx: Context) {
        try {
            val pm = ctx.packageManager
            val intent = pm.getLaunchIntentForPackage(ctx.packageName)
            val cn = intent?.component
            if (cn != null) {
                val main = android.content.Intent.makeRestartActivityTask(cn)
                ctx.startActivity(main)
            }
        } catch (e: Exception) {
            Log.e(TAG, "restart intent failed: ${e.message}")
        }
        // 结束当前进程，保证干净启动
        android.os.Process.killProcess(android.os.Process.myPid())
        kotlin.system.exitProcess(0)
    }

    // --- internal ---

    private fun ensurePartitionDirs(files: File) {
        // 保留区目录预先存在，避免与临时区混放
        listOf(
            "linren/plugins",
            "linren/work",
            "linren/reset",
            "linren/tmp",
            "linren/cache",
            "linren/runtime",
            "linren/webview-cache"
        ).forEach { rel ->
            File(files, rel).mkdirs()
        }
    }

    private fun resolveScript(files: File): File? {
        val candidates = listOf(
            File(files, "linren/guest/manual-reset.sh"),
            File(files, "root/usr/local/share/linren/guest/manual-reset.sh")
        )
        return candidates.firstOrNull { it.isFile }
    }

    private fun runScript(script: File, filesPath: String): Boolean {
        return try {
            script.setExecutable(true)
            val pb = ProcessBuilder("/system/bin/sh", script.absolutePath, filesPath)
            pb.redirectErrorStream(true)
            val p = pb.start()
            val out = p.inputStream.bufferedReader().readText()
            val code = p.waitFor()
            Log.i(TAG, "manual-reset.sh exit=$code\n$out")
            code == 0
        } catch (e: Exception) {
            Log.e(TAG, "runScript: ${e.message}")
            false
        }
    }

    /** 脚本缺失时的宿主内兜底清空（同样只动临时区）。 */
    private fun fallbackWipe(files: File): Boolean {
        val temps = listOf(
            "linren/tmp", "linren/cache", "linren/runtime", "linren/webview-cache",
            "root/tmp", "root/var/tmp", "root/var/cache",
            "root/root/.cache", "root/root/.linren/pty", "root/root/.linren/tmp"
        )
        temps.forEach { rel ->
            val d = File(files, rel)
            if (d.exists()) {
                d.deleteRecursively()
            }
            d.mkdirs()
        }
        listOf("linren/state", "linren/agent.pid", "linren/agent.port").forEach {
            File(files, it).delete()
        }
        val stamp = SimpleDateFormat("yyyy-MM-dd HH:mm:ss Z", Locale.US).format(Date())
        val last = File(files, "linren/reset/reset.last")
        last.parentFile?.mkdirs()
        last.writeText("time=$stamp\nresult=ok\ncleared=fallback\nfailed=\nfiles=${files.absolutePath}\n")
        appendHostLog(files, "fallback wipe done")
        return true
    }

    private fun appendHostLog(files: File, msg: String) {
        try {
            val log = File(files, "linren/reset/reset.log")
            log.parentFile?.mkdirs()
            val stamp = SimpleDateFormat("yyyy-MM-dd HH:mm:ss Z", Locale.US).format(Date())
            log.appendText("[$stamp] host: $msg\n")
        } catch (_: Exception) {}
    }
}

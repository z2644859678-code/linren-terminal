package com.linren.terminal

import android.content.Context
import android.os.PowerManager
import java.util.concurrent.atomic.AtomicInteger

/**
 * AI 任务运行期保活：持有 PARTIAL_WAKE_LOCK 并刷新前台服务通知文案。
 *
 * 切后台后任务由后台线程继续执行（不随界面销毁而停止）：WakeLock 防止 CPU 休眠/冻结，
 * 前台服务通知显示「AI 正在工作」，用户随时能看到任务仍在跑；任务结束立即释放。
 */
internal object LinrenKeepAlive {
    private const val WAKE_TIMEOUT_MS = 2 * 60 * 60 * 1000L
    private const val IDLE_TEXT = "本地终端运行中"
    private val active = AtomicInteger(0)

    @Volatile
    private var appCtx: Context? = null

    private var lock: PowerManager.WakeLock? = null

    fun init(ctx: Context) {
        appCtx = ctx.applicationContext
    }

    @Synchronized
    fun begin(taskId: String) {
        val n = active.incrementAndGet()
        val ctx = appCtx ?: return
        if (n == 1) {
            runCatching {
                val pm = ctx.getSystemService(Context.POWER_SERVICE) as PowerManager
                val wl = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "linren:ai-task")
                wl.setReferenceCounted(false)
                wl.acquire(WAKE_TIMEOUT_MS)
                lock = wl
            }
        }
        val short = if (taskId.length > 12) taskId.take(12) + "…" else taskId
        runCatching { BootstrapService.updateNotification(ctx, "AI 正在工作（$short），切到后台也会继续…") }
    }

    @Synchronized
    fun end() {
        if (active.get() <= 0) return
        val n = active.decrementAndGet()
        if (n > 0) return
        runCatching { lock?.release() }
        lock = null
        appCtx?.let { runCatching { BootstrapService.updateNotification(it, IDLE_TEXT) } }
    }
}

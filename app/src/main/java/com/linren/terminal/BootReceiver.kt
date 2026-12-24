package com.linren.terminal

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** 开机后自动拉起本地运行时（用户仍可强制停止应用来关闭）。 */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (Intent.ACTION_BOOT_COMPLETED == intent.action) {
            BootstrapService.start(context.applicationContext)
        }
    }
}

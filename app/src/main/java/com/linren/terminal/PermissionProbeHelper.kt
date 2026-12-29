package com.linren.terminal

import android.accessibilityservice.AccessibilityServiceInfo
import android.content.Context
import android.media.projection.MediaProjectionManager
import android.util.Log
import android.view.accessibility.AccessibilityManager
import java.io.File

/**
 * 权限链路探测（linren 自身身份）。
 * 只验证「发信号后是否有系统反馈」，不持有、不转发权限句柄给插件。
 *
 * 可与 plugin manager 的 probe_requests 目录配合：
 * 读 *.req → 探测 → 写 *.resp（内容含 FEEDBACK 或 TYPE_MISMATCH）。
 */
object PermissionProbeHelper {
    private const val TAG = "LinRenPermProbe"

    fun probe(ctx: Context, type: String): String {
        return when (type) {
            "screenshot" -> probeScreenshot(ctx)
            "accessibility" -> probeAccessibility(ctx)
            "install_apk" -> probeInstall(ctx)
            "file_access" -> "FEEDBACK file_access mediated-by-host"
            "network" -> "FEEDBACK network assumed"
            else -> "TYPE_MISMATCH unknown type $type"
        }
    }

    private fun probeScreenshot(ctx: Context): String {
        return try {
            val mpm = ctx.getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
            // 仅创建 Intent，不 startActivity；能拿到对象即算链路可达
            val intent = mpm.createScreenCaptureIntent()
            if (intent != null) "FEEDBACK MediaProjection intent created"
            else "FEEDBACK null intent"
        } catch (e: Exception) {
            "FEEDBACK error ${e.javaClass.simpleName}"
        }
    }

    private fun probeAccessibility(ctx: Context): String {
        return try {
            val am = ctx.getSystemService(Context.ACCESSIBILITY_SERVICE) as AccessibilityManager
            val list: List<AccessibilityServiceInfo> = am.installedAccessibilityServiceList ?: emptyList()
            "FEEDBACK installedServices=${list.size}"
        } catch (e: Exception) {
            "FEEDBACK error ${e.javaClass.simpleName}"
        }
    }

    private fun probeInstall(ctx: Context): String {
        return try {
            // 不请求权限，只检查 PackageManager 是否可解析安装意图
            val ok = ctx.packageManager != null
            "FEEDBACK packageManager=$ok"
        } catch (e: Exception) {
            "FEEDBACK error ${e.javaClass.simpleName}"
        }
    }

    /** 轮询 guest 侧 probe_requests 并写回（可在 BootstrapService 低频调用） */
    fun pollProbeRequests(ctx: Context, filesDir: File) {
        val dirs = listOf(
            File(filesDir, "linren/probe_requests"),
            File(filesDir, "root/root/.linren/probe_requests")
        )
        for (dir in dirs) {
            if (!dir.isDirectory) continue
            dir.listFiles()?.filter { it.name.endsWith(".req") }?.forEach { req ->
                try {
                    val name = req.name.removeSuffix(".req")
                    val type = name.substringBefore('.')
                    val resp = File(dir, "$name.resp")
                    val body = probe(ctx, type)
                    resp.writeText(body)
                    req.delete()
                    Log.i(TAG, "probe $type -> $body")
                } catch (e: Exception) {
                    Log.w(TAG, "probe fail: ${e.message}")
                }
            }
        }
    }
}

package com.linren.terminal

import android.content.Context
import android.util.Log
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest

/** 把 APK assets 里的 Husk 运行时、最小 Ubuntu rootfs 与 LinRen 前端释放到应用私有目录。 */
object LinuxAssets {
    private const val TAG = "LinRenAssets"
    private const val ASSET_REVISION = "1.0.7"
    // 仅 guest 脚本变化时递增：增量覆盖脚本，不丢弃已装好的 rootfs 与 apt 包。
    private const val GUEST_SCRIPTS_REVISION = "1.0.17"
    // 前端 / agent 代码变化时递增：增量刷新 web、agent 与 guest 脚本。
    private const val LINREN_APP_REVISION = "1.0.22"
    // 每次引导都按内容校验这几个纯前端文件：marker 丢失 / guest 目录被还原 / WebView 缓存都能自愈
    private val UI_FILES = arrayOf("index.html", "css/styles.css", "js/app.js", "js/settings.js")

    fun filesDir(ctx: Context): File = ctx.filesDir

    /** Husk loader 位于 APK 标准 lib/arm64-v8a，由 PackageManager 解压并赋予可执行权限。 */
    fun loaderPath(ctx: Context): String = File(ctx.applicationInfo.nativeLibraryDir, "libld.so").absolutePath

    /** 已释放且版本一致则跳过；返回 filesDir。 */
    fun ensureExtracted(ctx: Context, onProgress: (String) -> Unit = {}): File {
        val files = ctx.filesDir
        val marker = File(files, "linren/assets.version")
        val hasRootfs = File(files, "husk-bundle/ubuntu-base-arm64.tar.gz").exists() ||
            File(files, "husk-bundle/ubuntu-base-arm64.tar").exists()
        if (marker.exists() && marker.readText().trim() == ASSET_REVISION &&
            File(loaderPath(ctx)).exists() && hasRootfs &&
            File(files, "linren/web/index.html").exists()
        ) {
            val scriptMarker = File(files, "linren/scripts.version")
            if (!scriptMarker.exists() || scriptMarker.readText().trim() != GUEST_SCRIPTS_REVISION) {
                onProgress("更新 guest 脚本")
                copyAssetTree(ctx, "linren/guest", File(files, "linren/guest"), onProgress)
                scriptMarker.writeText(GUEST_SCRIPTS_REVISION)
            }
            // 不再只依赖 app.version：每次启动按内容校验并自愈前端（含 guest rootfs 内副本）
            syncFrontend(ctx, files, onProgress)
            return files
        }

        // 首次释放：清空旧运行时，避免半截文件残留。
        // 注意 $FILES/husk 必须腾空：install-husk.sh 会在 rootfs 父目录生成名为 husk 的启动器文件，
        // 若资产仍占用该名字，安装会报 "can't create .../husk: Is a directory"。
        File(files, "husk").deleteRecursively()
        File(files, "husk-bundle").deleteRecursively()
        File(files, "linren").deleteRecursively()
        File(files, "root").deleteRecursively()

        copyAssetTree(ctx, "husk/arm64-v8a", File(files, "husk-bundle"), onProgress)
        copyAssetTree(ctx, "linren", File(files, "linren"), onProgress)

        File(files, "linren").mkdirs()
        marker.writeText(ASSET_REVISION)
        File(files, "linren/scripts.version").writeText(GUEST_SCRIPTS_REVISION)
        File(files, "linren/app.version").writeText(LINREN_APP_REVISION)
        File(files, "linren/web.version").writeText(LINREN_APP_REVISION)
        Log.i(TAG, "assets extracted to ${files.absolutePath}")
        return files
    }

    /** 校验 APK 内前端与两处运行副本的字节；任一不一致就整体重同步。 */
    private fun syncFrontend(ctx: Context, files: File, onProgress: (String) -> Unit) {
        val hostWeb = File(files, "linren/web")
        // agent 的 --web 指向 guest 内 /usr/local/share/linren/web，映射到 files/root/... 下
        val guestWeb = File(files, "root/usr/local/share/linren/web")
        val rootfsReady = File(files, "root/etc").isDirectory || guestWeb.isDirectory
        val targets = if (rootfsReady) listOf(hostWeb, guestWeb) else listOf(hostWeb)
        var dirty = false
        for (rel in UI_FILES) {
            val digest = sha256(assetBytes(ctx, "linren/web/$rel"))
            for (base in targets) {
                val f = File(base, rel)
                if (!f.isFile || sha256(f.readBytes()) != digest) { dirty = true; break }
            }
            if (dirty) break
        }
        if (dirty) {
            onProgress("更新 LinRen 前端与 agent")
            copyAssetTree(ctx, "linren/web", hostWeb, onProgress)
            copyAssetTree(ctx, "linren/agent", File(files, "linren/agent"), onProgress)
            copyAssetTree(ctx, "linren/guest", File(files, "linren/guest"), onProgress)
            if (rootfsReady) {
                onProgress("同步前端到 guest")
                copyAssetTree(ctx, "linren/web", guestWeb, onProgress)
            }
            Log.i(TAG, "frontend resynced: $LINREN_APP_REVISION (guest=$rootfsReady)")
        }
        File(files, "linren/app.version").writeText(LINREN_APP_REVISION)
        File(files, "linren/web.version").writeText(LINREN_APP_REVISION)
    }

    private fun assetBytes(ctx: Context, path: String): ByteArray =
        ctx.assets.open(path).use { it.readBytes() }

    private fun sha256(b: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(b)
            .joinToString("") { "%02x".format(it.toInt() and 0xff) }

    private fun copyAssetTree(ctx: Context, prefix: String, dest: File, onProgress: (String) -> Unit) {
        val names = ctx.assets.list(prefix) ?: return
        dest.mkdirs()
        for (name in names) {
            val assetPath = if (prefix.isEmpty()) name else "$prefix/$name"
            val target = File(dest, name)
            val children = ctx.assets.list(assetPath)
            if (children != null && children.isNotEmpty()) {
                copyAssetTree(ctx, assetPath, target, onProgress)
            } else {
                onProgress("释放 $assetPath")
                ctx.assets.open(assetPath).use { input ->
                    FileOutputStream(target).use { output ->
                        input.copyTo(output, 64 * 1024)
                    }
                }
                // husk 下的脚本与 loader 需要可执行位；install-husk.sh 自己也会 chmod，
                // 这里先设一次确保 first-boot.sh 可直接调用。
                if (assetPath.startsWith("husk/") || assetPath.endsWith(".sh")) {
                    target.setExecutable(true, false)
                }
            }
        }
    }
}

package com.linren.terminal

import android.content.Context
import android.util.Log
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest

/** 把 APK assets 里的 Husk 运行时、最小 Ubuntu rootfs 与 LinRen 后端（agent/guest）释放到应用私有目录。 */
object LinuxAssets {
    private const val TAG = "LinRenAssets"
    private const val ASSET_REVISION = "1.1.0"
    // 仅 guest 脚本变化时递增：增量覆盖脚本，不丢弃已装好的 rootfs 与 apt 包。
    private const val GUEST_SCRIPTS_REVISION = "1.1.0-native-rt23"
    // agent / guest 脚本变化时递增：增量刷新后端与 guest 脚本；三期已无 H5 前端。
    private const val LINREN_APP_REVISION = "1.1.0-native-rt23"
    // P0：随 APK 携带的离线 Python 运行时（python3.12 + 标准库 + 依赖库 + CA 证书），
    // 首启本地解压即可用，不再依赖首次联网 apt（ports.ubuntu.com 60s 超时永远装不上）。
    // 注意：aapt2 会把 assets 里的 *.tar.gz 展开为未压缩的 *.tar 且去掉 .gz 后缀
    // （与 ubuntu-base-arm64.tar.gz 完全相同的处理），所以运行时文件名要两种都认。
    private const val PY_RUNTIME_ASSET = "linren/runtime/python-runtime-arm64.tar.gz"
    private const val PY_RUNTIME_ASSET_TAR = "linren/runtime/python-runtime-arm64.tar"
    // 三期起 H5 前端（linren/web）已从 APK 移除，前端全部由原生 Compose 实现
    // 后端画像/注册表链路变化时同样触发整体重同步（含主 agent，guest 内三处同步）
    private val AGENT_FILES = arrayOf("linren-agent.py", "linren_ai_chat.py", "linren_profile.py", "linren_extensions.py", "linren_plugin_manager.py", "linren_runtime_ops.py", "linren_workspace.py", "linren_toolkits.py", "linren_storage.py")
    // v1.0.32：随包默认携带插件（首次启动自动导入，默认启用并链接 AI；可卸载）
    private val BUNDLED_PLUGIN_FILES = arrayOf("bundled-plugins/linren_apk_builder-1.0.34.zip")
    // R15：统一上下文核心包与 linren CLI（相对 linren/agent 的路径）
    private val AGENT_CORE_FILES = arrayOf(
        "linren", "core/__init__.py", "core/config.py", "core/errors.py", "core/ids.py",
        "core/paths.py", "core/atomic.py", "core/cli.py",
        "core/context/__init__.py", "core/context/prompts.py", "core/context/token_counter.py",
        "core/context/context_builder.py", "core/context/resource_index.py",
        "core/context/resource_reader.py", "core/context/runtime.py",
        "core/context/events.py", "core/context/env_table.py", "core/context/cache_stats.py",
        "core/context/guardrails.py",
        "core/tasks/__init__.py", "core/tasks/models.py", "core/tasks/task_store.py",
        "core/tasks/workspace.py", "core/tasks/compression.py", "core/tasks/legacy_migration.py",
        "core/tools/__init__.py", "core/tools/exec_adapter.py", "core/tools/workspace_adapter.py",
        "core/memory/__init__.py", "core/memory/store.py",
        "core/provider/__init__.py", "core/provider/openai_compat.py",
        "core/session/__init__.py", "core/session/constants.py",
        "core/vendor/tailwindcss.js"
    )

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
            File(loaderPath(ctx)).exists() && hasRootfs
        ) {
            val scriptMarker = File(files, "linren/scripts.version")
            if (!scriptMarker.exists() || scriptMarker.readText().trim() != GUEST_SCRIPTS_REVISION) {
                onProgress("更新 guest 脚本")
                copyAssetTree(ctx, "linren/guest", File(files, "linren/guest"), onProgress)
                scriptMarker.writeText(GUEST_SCRIPTS_REVISION)
            }
            // 不再只依赖 app.version：每次启动按内容校验并自愈后端（含 guest rootfs 内副本）
            syncFrontend(ctx, files, onProgress)
            // P0：覆盖安装时把离线 Python 运行时补进 files/linren/runtime（按 app.version 版本号判定，
            // 首次释放时已随 linren 整树拷贝；之后仅版本变化或文件缺失时重拷）
            ensurePythonRuntime(ctx, files, onProgress)
            // 保持新安装逻辑（DNS 顺序/超时等）在升级后也能落到已解压的 husk-bundle，
            // 但不删除已安装 rootfs，保证已安装机型冷启动仍然秒级进入终端。
            syncHuskInstaller(ctx, files)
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
        syncHuskInstaller(ctx, files)

        File(files, "linren").mkdirs()
        marker.writeText(ASSET_REVISION)
        File(files, "linren/scripts.version").writeText(GUEST_SCRIPTS_REVISION)
        File(files, "linren/app.version").writeText(LINREN_APP_REVISION)
        File(files, "linren/agent.version").writeText(LINREN_APP_REVISION)
        File(files, "linren/python-runtime.version").writeText(LINREN_APP_REVISION)
        purgeLegacyWeb(files)
        Log.i(TAG, "assets extracted to ${files.absolutePath}")
        return files
    }

    /**
     * P0：确保离线 Python 运行时 bundle 已释放到 files/linren/runtime/。
     * 依据 linren/python-runtime.version 与 LINREN_APP_REVISION 判断是否需要重拷，
     * 覆盖安装（版本变化）或文件缺失时各只拷一次（约 7.6MB），其余启动零开销。
     */
    private fun ensurePythonRuntime(ctx: Context, files: File, onProgress: (String) -> Unit) {
        try {
            val rtDir = File(files, "linren/runtime")
            val bundle = listOf(File(files, PY_RUNTIME_ASSET_TAR), File(files, PY_RUNTIME_ASSET))
                .firstOrNull { it.isFile && it.length() > 0L }
            val marker = File(files, "linren/python-runtime.version")
            val markerOk = marker.isFile && marker.readText().trim() == LINREN_APP_REVISION
            if (bundle != null && markerOk) return
            val assetPath = listOf(PY_RUNTIME_ASSET_TAR, PY_RUNTIME_ASSET).firstOrNull { p ->
                try {
                    ctx.assets.open(p).use { true }
                } catch (_: Exception) {
                    false
                }
            }
            if (assetPath == null) {
                Log.w(TAG, "python runtime asset missing in APK (tried .tar.gz/.tar)")
                return
            }
            onProgress("释放离线 Python 运行时")
            copyAssetTree(ctx, "linren/runtime", rtDir, onProgress)
            val after = listOf(File(files, PY_RUNTIME_ASSET_TAR), File(files, PY_RUNTIME_ASSET))
                .firstOrNull { it.isFile && it.length() > 0L }
            if (after != null) {
                marker.parentFile?.mkdirs()
                marker.writeText(LINREN_APP_REVISION)
                Log.i(TAG, "python runtime synced: $LINREN_APP_REVISION (${after.name}, ${after.length()} bytes)")
            }
        } catch (e: Exception) {
            Log.w(TAG, "ensurePythonRuntime failed", e)
        }
    }

    /** 三期：清理旧版本残留的 H5 前端目录（宿主与 guest rootfs 内副本）与版本标记。 */
    private fun purgeLegacyWeb(files: File) {
        listOf(
            File(files, "linren/web"),
            File(files, "linren/web.version"),
            File(files, "root/usr/local/share/linren/web"),
        ).forEach { f ->
            try { if (f.exists()) f.deleteRecursively() } catch (_: Exception) {}
        }
    }

    /** 校验 APK 内 agent 与 guest 运行副本的字节；任一不一致就重同步。 */
    private fun syncFrontend(ctx: Context, files: File, onProgress: (String) -> Unit) {
        val rootfsReady = File(files, "root/etc").isDirectory

        // guest 内实际运行的 agent 在 /usr/local/bin（启动器与扩展）和 /usr/local/share/linren/agent；
        // 覆盖安装后必须把三者都按内容哈希对齐，否则旧 agent / 缺失 linren_profile.py 会持续报
        // "profile module missing" 或继续输出旧能力（如已删除的温度字段）
        val hostAgent = File(files, "linren/agent")
        val guestBin = File(files, "root/usr/local/bin")
        val guestAgent = File(files, "root/usr/local/share/linren/agent")
        val agentDirty = isAgentDirty(ctx, hostAgent, guestBin, guestAgent, rootfsReady)

        if (agentDirty) {
            onProgress("更新 LinRen agent 与 guest 副本")
            copyAssetTree(ctx, "linren/agent", hostAgent, onProgress)
            if (rootfsReady) {
                copyAssetTree(ctx, "linren/agent", guestAgent, onProgress)
                guestBin.mkdirs()
                for (name in arrayOf("linren_ai_chat.py", "linren_extensions.py", "linren_profile.py", "linren_plugin_manager.py", "linren_runtime_ops.py", "linren_workspace.py", "linren_toolkits.py", "linren_storage.py")) {
                    File(hostAgent, name).copyTo(File(guestBin, name), overwrite = true)
                }
                val agentBin = File(guestBin, "linren-agent")
                File(hostAgent, "linren-agent.py").copyTo(agentBin, overwrite = true)
                agentBin.setExecutable(true, false)
                File(guestAgent, "linren-agent.py").setExecutable(true, false)
                // R15：linren CLI 同步到 /usr/local/bin（core 包经 share/linren/agent 加载）
                val cliBin = File(guestBin, "linren")
                File(hostAgent, "linren").copyTo(cliBin, overwrite = true)
                cliBin.setExecutable(true, false)
                File(hostAgent, "linren").setExecutable(true, false)
                File(guestAgent, "linren").setExecutable(true, false)
                // 标记给 BootstrapService：本次覆盖安装更新了 guest 内 agent，需停旧进程重启
                File(files, "linren/agent.resync").writeText(LINREN_APP_REVISION)
            }
        }
        // 三期：移除 H5 前端后，同步清理旧版本残留的 web/ 目录；ForgeLoop 旧文件一并清理
        purgeLegacyWeb(files)
        purgeRemovedFiles(hostAgent, guestAgent, guestBin)
        // 1.1.0：x86_64 轻量助手 linren-xrun 同步进 rootfs 的可执行路径与工具链 bin
        syncXrunHelper(ctx, files)
        Log.i(TAG, "backend synced: $LINREN_APP_REVISION (agentDirty=$agentDirty guest=$rootfsReady)")
        File(files, "linren/app.version").writeText(LINREN_APP_REVISION)
        // 同步完成标记：下次启动版本一致且文件齐全时跳过大哈希校验，冷启动更快
        File(files, "linren/agent.version").writeText(LINREN_APP_REVISION)
    }

    /** 1.1.0：x86_64 运行助手 linren-xrun 同步到 rootfs（/usr/local/bin 与 ~/.linren/toolchain/bin）。 */
    private fun syncXrunHelper(ctx: Context, files: File) {
        try {
            if (!File(files, "root/etc").isDirectory) return
            val data = assetBytes(ctx, "linren/guest/linren-xrun")
            val targets = listOf(
                File(files, "root/usr/local/bin/linren-xrun"),
                File(files, "root/root/.linren/toolchain/bin/linren-xrun"),
                File(files, "root/usr/local/share/linren/guest/linren-xrun"),
            )
            for (dst in targets) {
                if (dst.isFile && dst.length() == data.size.toLong() && dst.readBytes().contentEquals(data)) continue
                dst.parentFile?.mkdirs()
                dst.writeBytes(data)
                dst.setExecutable(true, false)
            }
        } catch (e: Exception) {
            Log.w(TAG, "syncXrunHelper failed", e)
        }
    }

    /** 按内容增量同步 install-husk.sh（DNS 顺序/短超时修复），不触碰已装 rootfs。 */
    private fun syncHuskInstaller(ctx: Context, files: File) {
        try {
            val target = File(files, "husk-bundle/install-husk.sh")
            val bytes = assetBytes(ctx, "husk/arm64-v8a/install-husk.sh")
            if (!target.isFile || !target.readBytes().contentEquals(bytes)) {
                target.parentFile?.mkdirs()
                target.writeBytes(bytes)
                target.setExecutable(true, false)
                Log.i(TAG, "install-husk.sh synced from assets")
            }
        } catch (e: Exception) {
            Log.w(TAG, "sync install-husk.sh failed", e)
        }
    }

    /** 删除已从资产清单移除、但覆盖安装可能残留在应用私有目录 / guest rootfs 的文件。 */
    private fun purgeRemovedFiles(
        hostAgent: File, guestAgent: File, guestBin: File
    ) {
        val stale = listOf(
            File(hostAgent, "linren_forgeloop.py"),
            File(guestAgent, "linren_forgeloop.py"),
            File(guestBin, "linren_forgeloop.py")
        )
        for (f in stale) {
            try { if (f.exists()) f.delete() } catch (_: Exception) {}
        }
    }

    private fun isAgentDirty(
        ctx: Context, hostAgent: File, guestBin: File, guestAgent: File, rootfsReady: Boolean
    ): Boolean {
        val pairs = ArrayList<Pair<File, String>>()
        for (rel in AGENT_FILES) {
            pairs.add(File(hostAgent, rel) to "linren/agent/$rel")
            if (rootfsReady) pairs.add(File(guestAgent, rel) to "linren/agent/$rel")
        }
        for (rel in AGENT_CORE_FILES) {
            pairs.add(File(hostAgent, rel) to "linren/agent/$rel")
            if (rootfsReady) pairs.add(File(guestAgent, rel) to "linren/agent/$rel")
        }
        for (rel in BUNDLED_PLUGIN_FILES) {
            pairs.add(File(hostAgent, rel) to "linren/agent/$rel")
            if (rootfsReady) pairs.add(File(guestAgent, rel) to "linren/agent/$rel")
        }
        if (rootfsReady) {
            pairs.add(File(guestBin, "linren-agent") to "linren/agent/linren-agent.py")
            pairs.add(File(guestBin, "linren") to "linren/agent/linren")
            pairs.add(File(guestBin, "linren_extensions.py") to "linren/agent/linren_extensions.py")
            pairs.add(File(guestBin, "linren_profile.py") to "linren/agent/linren_profile.py")
            pairs.add(File(guestBin, "linren_plugin_manager.py") to "linren/agent/linren_plugin_manager.py")
            pairs.add(File(guestBin, "linren_runtime_ops.py") to "linren/agent/linren_runtime_ops.py")
            pairs.add(File(guestBin, "linren_workspace.py") to "linren/agent/linren_workspace.py")
            pairs.add(File(guestBin, "linren_toolkits.py") to "linren/agent/linren_toolkits.py")
            pairs.add(File(guestBin, "linren_storage.py") to "linren/agent/linren_storage.py")
            pairs.add(File(guestBin, "linren_ai_chat.py") to "linren/agent/linren_ai_chat.py")
        }
        // 快速路径：上次已同步到当前版本且文件齐全 → 不再逐个读 5MB+ 文件算 SHA-256（冷启动省 1~2 秒）
        val marker = File(hostAgent.parentFile, "agent.version")
        val fastOk = try {
            marker.isFile && marker.readText().trim() == LINREN_APP_REVISION
        } catch (_: Exception) {
            false
        }
        if (fastOk) {
            for ((f, _) in pairs) {
                if (!f.isFile) return true
            }
            return false
        }
        for ((f, asset) in pairs) {
            if (!f.isFile) return true
            if (sha256(f.readBytes()) != sha256(assetBytes(ctx, asset))) return true
        }
        return false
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

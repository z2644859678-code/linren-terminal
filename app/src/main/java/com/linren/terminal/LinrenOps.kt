package com.linren.terminal

import android.os.Build
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** 插件（/api/plugins/list 一条记录的原生投影）。 */
internal data class PluginInfo(
    val id: String,
    val name: String,
    val displayName: String,
    val shortName: String,
    val version: String,
    val type: String,
    val capabilities: List<String>,
    val source: String,
    val bundled: Boolean,
    val state: String,
    val enabled: Boolean,
    val auto: Boolean,
    val autoInvoking: Boolean,
    val locked: Boolean,
    val linkStatus: String,
    val blueCode: String,
) {
    val group: String
        get() = when {
            bundled -> "builtin"
            source == "ai-generated" -> "ai"
            else -> "user"
        }

    val linkText: String
        get() = when (linkStatus) {
            "ok" -> "连接正常"
            "failed", "error" -> "连接异常"
            "timeout" -> "连接超时"
            else -> "连接未验证"
        }

    /** 与 H5 linren-ops.js humanPluginState 同语义的状态描述。 */
    val desc: String
        get() = buildString {
            when {
                locked -> append("已锁定 · $linkText · 需解锁")
                enabled -> append("已启用 · $linkText")
                auto -> append("已停止 · AI 自动待命 · $linkText")
                else -> append("已停止 · $linkText")
            }
            if (bundled) append(" · 默认携带")
            if (blueCode.isNotBlank()) append(" · $blueCode")
            if (autoInvoking) append(" · AI 调用中（结束自动关闭）")
        }

    val badge: String get() = (shortName.ifBlank { displayName }.ifBlank { name }).take(5).ifBlank { "插件" }
    val tag: String get() = (type.ifBlank { if (version.isNotBlank()) "v$version" else "插件" }).take(5)
    val title: String get() = displayName.ifBlank { name }.ifBlank { badge }

    val copySnippet: String
        get() = listOf(
            "// LinRen终端插件: $name ($id)",
            "// 来源: " + (if (bundled) "默认携带" else if (source == "ai-generated") "AI 自生成" else "用户导入"),
            "// 说明: $desc",
            "export default { id: '$id', name: '$name', run() { return 'OK'; } };",
        ).joinToString("\n")
}

internal data class ToolkitItem(
    val project: String,
    val note: String,
    val files: Int,
    val bytes: Long,
    val lastUsedAt: String,
    val idleHours: Double,
)

internal data class ToolkitArchive(
    val id: String,
    val file: String,
    val project: String,
    val note: String,
    val files: Int,
    val bytes: Long,
    val zipBytes: Long,
    val archivedAtText: String,
    val zone: String = "toolkits",
    val zoneLabel: String = "",
    val name: String = "",
    val sessionId: String = "",
)

internal data class CleanupInfo(
    val id: String,
    val name: String,
    val paths: String,
    val mb: Double?,
    val bytes: Long?,
)

internal data class RuntimeSnapshot(
    val perfMode: String = "balanced",
    val conc: Int = 8,
    val concUnlimited: Boolean = false,
    val ccacheOn: Boolean = false,
    val tmpfsOn: Boolean = false,
    val dlCacheOn: Boolean = false,
    val ccacheInstalling: Boolean = false,
    val ccacheError: String = "",
    val autoMode: Boolean = false,
    val probeResult: String = "未探测",
    val probeStatus: String = "待机",
    val probeTs: String = "",
    val probeSuggest: Int? = null,
    val probeSafe: Int? = null,
    val heal: Map<String, String> = emptyMap(),
    val healEnabled: Map<String, Boolean> = emptyMap(),
    val nproc: Int = 0,
    val cleanup: List<CleanupInfo> = emptyList(),
    val loaded: Boolean = false,
) {
    val cleanupTotalMb: Double?
        get() = if (cleanup.isEmpty() || cleanup.any { it.mb == null }) null else cleanup.sumOf { it.mb ?: 0.0 }

    val perfLabel: String
        get() = when (perfMode) {
            "eco" -> "省电"
            "max" -> "满血"
            "balanced" -> "均衡"
            else -> perfMode.ifBlank { "未知" }
        }
}

internal data class CacheSnapshot(
    val ccache: Long? = null,
    val tmpfs: Long? = null,
    val dlCache: Long? = null,
    val total: Long? = null,
)

internal data class ServicesConfig(
    val searchOn: Boolean = false,
    val searchEndpoint: String = "",
    val githubToken: String = "",
    val githubPrefer: Boolean = true,
    val mcpJson: String = "[]",
    val mcpEnabled: Boolean = false,
    val loaded: Boolean = false,
)

internal fun fmtBytesShort(n: Long?): String = when {
    n == null -> "--"
    n >= 1048576 -> String.format(Locale.US, "%.1f MB", n / 1048576.0)
    n >= 1024 -> String.format(Locale.US, "%.1f KB", n / 1024.0)
    else -> "$n B"
}

internal fun fmtMbShort(n: Double?): String {
    if (n == null) return "--"
    val s = String.format(Locale.US, "%.2f", n).trimEnd('0').trimEnd('.')
    return "$s MB"
}

private fun jsonErr(o: JSONObject?): String {
    if (o == null) return "无响应"
    val e = o.opt("error")
    if (e is JSONObject) {
        val m = e.optString("message")
        if (m.isNotBlank()) return m
    }
    if (e != null && e != JSONObject.NULL) {
        val s = e.toString()
        if (s.isNotBlank()) return s
    }
    return o.optString("message").ifBlank { "操作失败" }
}

/**
 * 设置页 / 插件 / 运行时运维 / 联网配置 / 断点续跑的原生数据层。
 * 一一对应 H5 的 linren-ops.js + linren-compat.js 中的后端调用，不保留 WebView 依赖。
 */
internal class LinrenOpsState(private val home: LinrenHomeState) {

    var runtime by mutableStateOf(RuntimeSnapshot())
        private set
    var plugins by mutableStateOf<List<PluginInfo>>(emptyList())
        private set
    var pluginsLoaded by mutableStateOf(false)
        private set
    var pluginsLoading by mutableStateOf(false)
        private set
    var pluginsError by mutableStateOf("")
        private set
    var toolkitsActive by mutableStateOf<List<ToolkitItem>>(emptyList())
        private set
    var toolkitsArchived by mutableStateOf<List<ToolkitArchive>>(emptyList())
        private set
    var toolkitsLoaded by mutableStateOf(false)
        private set
    var toolkitsIdleHours by mutableStateOf(12.0)
        private set

    var cache by mutableStateOf(CacheSnapshot())
        private set

    var services by mutableStateOf(ServicesConfig())
        private set

    var checkpointPolicy by mutableStateOf<JSONObject?>(null)
        private set
    var tasks by mutableStateOf<List<JSONObject>>(emptyList())
        private set
    var checkpointLoaded by mutableStateOf(false)
        private set
    var checkpointImplemented by mutableStateOf<Boolean?>(null)
        private set
    var checkpointText by mutableStateOf("--")
        private set

    /** 当前进行中的操作标签集合；按页面/功能隔离，单项耗时不会锁死整个设置区。 */
    var busyTags by mutableStateOf<Set<String>>(emptySet())
        private set

    /** 兼容旧读取：当前正在运行的任一操作标签，空闲为空串。 */
    val busy: String
        get() = busyTags.firstOrNull().orEmpty()

    fun isBusy(vararg tags: String): Boolean = tags.any { it in busyTags }

    var importingPlugin by mutableStateOf(false)
        private set

    private val cfg get() = home.buildCfg()

    private fun launchBusy(tag: String, block: suspend () -> Unit) {
        if (tag in busyTags) {
            home.toast("该操作正在处理，请稍候")
            return
        }
        busyTags = busyTags + tag
        home.scope.launch {
            try {
                block()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                home.toast(e.message ?: "操作失败")
            } finally {
                busyTags = busyTags - tag
            }
        }
    }

    // ------------------------------------------------------------------ 运行时状态

    fun refreshRuntime() {
        home.scope.launch {
            val r = runCatching { LinrenHttp.getJson(cfg, "/api/runtime/status") }.getOrNull() ?: return@launch
            if (!r.optBoolean("ok")) return@launch
            runtime = parseRuntime(r)
        }
    }

    private fun parseRuntime(r: JSONObject): RuntimeSnapshot {
        val s = r.optJSONObject("state") ?: JSONObject()
        val probe = s.optJSONObject("probe") ?: JSONObject()
        val healObj = s.optJSONObject("heal") ?: JSONObject()
        val heal = LinkedHashMap<String, String>()
        val healEnabled = LinkedHashMap<String, Boolean>()
        healObj.keys().forEach { k ->
            val o = healObj.optJSONObject(k) ?: return@forEach
            heal[k] = o.optString("last").ifBlank { "待检查" }
            healEnabled[k] = o.optBoolean("enabled", true)
        }
        val cleanup = ArrayList<CleanupInfo>()
        val cleanupObj = r.optJSONObject("cleanup")
        cleanupObj?.keys()?.forEach { k ->
            val o = cleanupObj.optJSONObject(k) ?: return@forEach
            val paths = o.optJSONArray("paths")?.let { arr ->
                (0 until arr.length()).joinToString(" · ") { arr.optString(it) }
            }.orEmpty()
            cleanup.add(
                CleanupInfo(
                    id = k,
                    name = o.optString("name").ifBlank { k },
                    paths = paths,
                    mb = if (o.has("mb") && !o.isNull("mb")) o.optDouble("mb") else null,
                    bytes = if (o.has("bytes") && !o.isNull("bytes")) o.optLong("bytes") else null,
                )
            )
        }
        return RuntimeSnapshot(
            perfMode = s.optString("perfMode").ifBlank { "balanced" },
            conc = s.optInt("conc", 8),
            concUnlimited = s.optBoolean("concUnlimited", false),
            ccacheOn = s.optBoolean("ccacheOn", false),
            tmpfsOn = s.optBoolean("tmpfsOn", false),
            dlCacheOn = s.optBoolean("dlCacheOn", false),
            ccacheInstalling = r.optBoolean("ccacheInstalling", false),
            ccacheError = r.optString("ccacheError").ifBlank {
                if (s.has("ccacheError") && !s.isNull("ccacheError")) s.optString("ccacheError") else ""
            },
            autoMode = s.optBoolean("autoMode", false),
            probeResult = probe.optString("result").ifBlank { "未探测" },
            probeStatus = probe.optString("status").ifBlank { "待机" },
            probeTs = probe.optString("ts"),
            probeSuggest = if (probe.has("suggest") && !probe.isNull("suggest")) probe.optInt("suggest") else null,
            probeSafe = if (probe.has("safe") && !probe.isNull("safe")) probe.optInt("safe") else null,
            heal = heal,
            healEnabled = healEnabled,
            nproc = r.optInt("nproc", 0),
            cleanup = cleanup,
            loaded = true,
        )
    }

    // ------------------------------------------------------------------ 清理 / 性能 / 并发 / 缓存加速

    fun cleanup(target: String) = launchBusy("cleanup") {
        val r = LinrenHttp.postJson(cfg, "/api/runtime/cleanup", JSONObject().put("target", target), 150_000)
        if (r.optBoolean("ok")) {
            val name = runtime.cleanup.firstOrNull { it.id == target }?.name ?: target
            val freed = r.optDouble("freedMb", 0.0)
            val bytes = r.optLong("freedBytes", 0L)
            home.toast(
                (if (target == "all") "一键全部清理" else "已清理 $name") +
                    "，真实释放 ${String.format(Locale.US, "%.2f", freed).trimEnd('0').trimEnd('.')} MB（$bytes 字节）"
            )
        } else {
            home.toast(jsonErr(r).let { if (it == "操作失败") "清理失败" else it })
        }
        refreshRuntime()
    }

    fun applyPerf(mode: String) = launchBusy("perf") {
        val r = LinrenHttp.postJson(cfg, "/api/runtime/perf", JSONObject().put("mode", mode), 20_000)
        if (r.optBoolean("ok")) {
            home.toast("性能档位已应用：$mode (jobs=${r.opt("jobs")?.toString() ?: "?"})")
        } else {
            home.toast(jsonErr(r))
        }
        refreshRuntime()
    }

    fun applyConc(conc: Int, unlimited: Boolean) = launchBusy("conc") {
        val body = JSONObject().apply {
            put("conc", conc.coerceIn(1, 32))
            put("unlimited", unlimited)
        }
        val r = LinrenHttp.postJson(cfg, "/api/runtime/conc", body, 20_000)
        if (r.optBoolean("ok")) {
            home.toast("并发已应用：${r.optInt("conc", conc)}")
        } else {
            home.toast(jsonErr(r))
        }
        refreshRuntime()
    }

    fun setAuto(on: Boolean) = launchBusy("auto") {
        val r = LinrenHttp.postJson(cfg, "/api/runtime/auto", JSONObject().put("on", on), 220_000)
        if (r.optBoolean("ok")) {
            home.toast(if (on) "自动调节已开并完成探测" else "已关闭自动调节")
        } else {
            home.toast(jsonErr(r))
        }
        refreshRuntime()
    }

    fun runProbe() = launchBusy("probe") {
        val r = LinrenHttp.postJson(cfg, "/api/runtime/probe", JSONObject(), 220_000)
        if (r.optBoolean("ok")) {
            val cancelled = r.optBoolean("cancelled", false)
            val result = r.optJSONObject("probe")?.optString("result").orEmpty()
            home.toast(if (cancelled) "探测已中止" else result.ifBlank { "探测完成" })
        } else {
            home.toast(jsonErr(r))
        }
        refreshRuntime()
    }

    fun cancelProbe() {
        home.scope.launch {
            val r = runCatching {
                LinrenHttp.postJson(cfg, "/api/runtime/probe/cancel", JSONObject(), 8_000)
            }.getOrNull()
            if (r?.optBoolean("ok") == true) home.toast("已请求中止探测") else home.toast(jsonErr(r))
        }
    }

    fun undoRuntime() = launchBusy("undo") {
        val r = LinrenHttp.postJson(cfg, "/api/runtime/undo", JSONObject(), 150_000)
        if (r.optBoolean("ok")) home.toast("已恢复上一次运行配置") else home.toast(jsonErr(r))
        refreshRuntime()
        refreshCache()
    }

    fun healCheck() = launchBusy("heal") {
        val r = LinrenHttp.postJson(cfg, "/api/runtime/heal", JSONObject(), 30_000)
        if (r.optBoolean("ok")) {
            val acts = r.optJSONArray("actions")
            val suffix = if (acts != null && acts.length() > 0) {
                "：" + (0 until acts.length()).joinToString("；") { acts.optString(it) }
            } else ""
            home.toast("自愈检查完成$suffix")
        } else {
            home.toast(jsonErr(r))
        }
        refreshRuntime()
    }

    // ------------------------------------------------------------------ 缓存占用 / 开关

    fun refreshCache() {
        home.scope.launch {
            val r = runCatching { LinrenHttp.getJson(cfg, "/api/profile/cache") }.getOrNull() ?: return@launch
            if (!r.optBoolean("ok")) return@launch
            val sub = r.optJSONObject("subdirs")
            cache = CacheSnapshot(
                ccache = if (sub?.has("ccache") == true && !sub.isNull("ccache")) sub.optLong("ccache") else null,
                tmpfs = if (sub?.has("tmpfs") == true && !sub.isNull("tmpfs")) sub.optLong("tmpfs") else null,
                dlCache = if (sub?.has("dl-cache") == true && !sub.isNull("dl-cache")) sub.optLong("dl-cache") else null,
                total = if (r.has("totalBytes") && !r.isNull("totalBytes")) r.optLong("totalBytes") else null,
            )
        }
    }

    fun setCcache(on: Boolean) = launchBusy("cache") {
        val r = LinrenHttp.postJson(cfg, "/api/runtime/ccache", JSONObject().put("on", on), 30_000)
        if (r.optBoolean("ok")) {
            if (r.optBoolean("installing", false)) {
                home.toast("正在后台安装 ccache，可继续操作其他设置")
                pollCcacheInstall()
            } else {
                home.toast(if (on) "ccache 已开启" else "ccache 已关闭")
            }
        } else {
            home.toast(jsonErr(r))
        }
        refreshRuntime()
        refreshCache()
    }

    private fun pollCcacheInstall() {
        home.scope.launch {
            repeat(90) {
                delay(2000)
                val r = runCatching { LinrenHttp.getJson(cfg, "/api/runtime/status") }.getOrNull() ?: return@repeat
                if (!r.optBoolean("ok")) return@repeat
                runtime = parseRuntime(r)
                if (!runtime.ccacheInstalling) {
                    if (runtime.ccacheOn) home.toast("ccache 已安装并开启")
                    else if (runtime.ccacheError.isNotBlank()) home.toast(runtime.ccacheError)
                    refreshCache()
                    return@launch
                }
            }
        }
    }

    fun clearCcache() = launchBusy("cache") {
        val r = LinrenHttp.postJson(cfg, "/api/runtime/ccache", JSONObject().put("clear", true), 90_000)
        if (r.optBoolean("ok")) {
            home.toast("已清理 ccache，释放 ${r.optDouble("freedMb", 0.0)} MB")
        } else {
            home.toast(jsonErr(r))
        }
        refreshRuntime()
        refreshCache()
    }

    fun setTmpfs(on: Boolean) = launchBusy("cache") {
        val body = JSONObject().apply {
            put("on", on)
            put("sizeMb", 256)
        }
        val r = LinrenHttp.postJson(cfg, "/api/runtime/tmpfs", body, 30_000)
        if (r.optBoolean("ok")) {
            home.toast(if (on) "tmpfs 已挂载" else "tmpfs 已卸载")
        } else {
            home.toast(jsonErr(r))
        }
        refreshRuntime()
        refreshCache()
    }

    fun clearTmpCache() = launchBusy("cache") {
        val r = LinrenHttp.postJson(cfg, "/api/runtime/cleanup", JSONObject().put("target", "tmp"), 90_000)
        if (r.optBoolean("ok")) {
            home.toast("已清理 /tmp 等临时目录，释放 ${r.optDouble("freedMb", 0.0)} MB")
        } else {
            home.toast(jsonErr(r))
        }
        refreshRuntime()
        refreshCache()
    }

    fun setDlCache(on: Boolean) = launchBusy("cache") {
        val r = LinrenHttp.postJson(cfg, "/api/runtime/dlcache", JSONObject().put("on", on), 20_000)
        if (r.optBoolean("ok")) {
            home.toast("下载缓存已更新")
        } else {
            home.toast(jsonErr(r))
        }
        refreshRuntime()
        refreshCache()
    }

    fun clearDlCache() = launchBusy("cache") {
        val r = LinrenHttp.postJson(cfg, "/api/runtime/dlcache", JSONObject().put("clear", true), 90_000)
        if (r.optBoolean("ok")) {
            home.toast("已清理下载缓存，释放 ${r.optDouble("freedMb", 0.0)} MB")
        } else {
            home.toast(jsonErr(r))
        }
        refreshRuntime()
        refreshCache()
    }

    // ------------------------------------------------------------------ 插件

    fun refreshPlugins() {
        if (pluginsLoading) return
        pluginsLoading = true
        home.scope.launch {
            try {
                val r = runCatching { LinrenHttp.getJson(cfg, "/api/plugins/list") }.getOrNull()
                if (r != null && r.optBoolean("ok")) {
                    val arr = r.optJSONArray("plugins") ?: JSONArray()
                    val out = ArrayList<PluginInfo>()
                    for (i in 0 until arr.length()) {
                        val o = arr.optJSONObject(i) ?: continue
                        out.add(parsePlugin(o))
                    }
                    plugins = out
                    pluginsLoaded = true
                    pluginsError = ""
                } else {
                    pluginsLoaded = false
                    pluginsError = r?.let { jsonErr(it) } ?: "插件列表加载失败"
                    home.toast("插件列表：$pluginsError")
                }
            } finally {
                pluginsLoading = false
            }
        }
    }

    private fun parsePlugin(o: JSONObject): PluginInfo {
        val id = o.optString("pluginId").ifBlank { o.optString("id") }
        val state = o.optString("state").ifBlank { "red" }
        val bundled = o.optBoolean("bundled") || o.optBoolean("builtin") || o.optString("source") == "bundled"
        val caps = ArrayList<String>()
        o.optJSONArray("capabilities")?.let { arr ->
            for (i in 0 until arr.length()) {
                val c = arr.optString(i)
                if (c.isNotBlank()) caps.add(c)
            }
        }
        return PluginInfo(
            id = id,
            name = o.optString("name"),
            displayName = o.optString("displayName"),
            shortName = o.optString("shortName"),
            version = o.optString("version"),
            type = o.optString("type"),
            capabilities = caps,
            source = o.optString("source"),
            bundled = bundled,
            state = state,
            enabled = o.optBoolean("enabled", state == "green"),
            auto = o.optBoolean("auto"),
            autoInvoking = o.optBoolean("autoInvoking"),
            locked = state == "locked",
            linkStatus = o.optString("linkStatus"),
            blueCode = o.optString("blueCode"),
        )
    }

    // ------------------------------------------------------------------ 工程工具包（AI 依赖自动归档）

    /** 有下载工具/依赖的工程目录：超过 idleHours 未使用会自动打包成 zip 归档。 */
    fun refreshToolkits() {
        home.scope.launch {
            val r = runCatching { LinrenHttp.getJson(cfg, "/api/toolkits") }.getOrNull() ?: return@launch
            if (!r.optBoolean("ok")) return@launch
            toolkitsIdleHours = r.optDouble("idleHours", 12.0)
            val act = ArrayList<ToolkitItem>()
            r.optJSONArray("active")?.let { arr ->
                for (i in 0 until arr.length()) {
                    val o = arr.optJSONObject(i) ?: continue
                    act.add(
                        ToolkitItem(
                            project = o.optString("project"),
                            note = o.optString("note"),
                            files = o.optInt("files"),
                            bytes = o.optLong("bytes"),
                            lastUsedAt = o.optString("lastUsedAt"),
                            idleHours = o.optDouble("idleHours", 0.0),
                        )
                    )
                }
            }
            val arc = ArrayList<ToolkitArchive>()
            fun parseArchive(o: JSONObject, defaultZone: String = "toolkits") {
                arc.add(
                    ToolkitArchive(
                        id = o.optString("id"),
                        file = o.optString("file"),
                        project = o.optString("project"),
                        note = o.optString("note"),
                        files = o.optInt("files"),
                        bytes = o.optLong("bytes"),
                        zipBytes = o.optLong("zipBytes"),
                        archivedAtText = o.optString("archivedAtText"),
                        zone = o.optString("zone").ifBlank { defaultZone },
                        zoneLabel = o.optString("zoneLabel"),
                        name = o.optString("name"),
                        sessionId = o.optString("sessionId"),
                    )
                )
            }
            val zones = r.optJSONArray("zones")
            if (zones != null && zones.length() > 0) {
                // 多分区（工具包区 / 插件区 / 下载包区）统一列出，恢复时按 zone 还原到对应位置
                for (zi in 0 until zones.length()) {
                    val z = zones.optJSONObject(zi) ?: continue
                    val zArc = z.optJSONArray("archives") ?: continue
                    for (i in 0 until zArc.length()) {
                        val o = zArc.optJSONObject(i) ?: continue
                        parseArchive(o, z.optString("zone").ifBlank { "toolkits" })
                    }
                }
            } else {
                r.optJSONArray("archives")?.let { arr ->
                    for (i in 0 until arr.length()) {
                        val o = arr.optJSONObject(i) ?: continue
                        parseArchive(o)
                    }
                }
            }
            toolkitsActive = act
            toolkitsArchived = arc
            toolkitsLoaded = true
        }
    }

    fun restoreToolkit(id: String, zone: String = "toolkits") = launchBusy("toolkit-restore") {
        val r = LinrenHttp.postJson(
            cfg, "/api/toolkits/restore",
            JSONObject().apply {
                put("archive", id)
                put("zone", zone)
            }, 120_000,
        )
        if (r.optBoolean("ok")) {
            val what = when (zone) {
                "plugins" -> "插件包"
                "packages" -> "下载包"
                else -> "工程工具包"
            }
            home.toast("已恢复${what}：${r.optString("project").ifBlank { r.optString("name") }}")
            refreshToolkits()
        } else {
            home.toast(jsonErr(r))
        }
    }

    fun sweepToolkits() = launchBusy("toolkit-sweep") {
        val r = LinrenHttp.postJson(cfg, "/api/toolkits/sweep", JSONObject(), 180_000)
        if (r.optBoolean("ok")) {
            val n = (r.optJSONArray("archived")?.length() ?: 0) +
                (r.optJSONObject("plugins")?.optJSONArray("archived")?.length() ?: 0) +
                (r.optJSONObject("packages")?.optJSONArray("archived")?.length() ?: 0)
            home.toast(if (n > 0) "已归档 $n 个闲置项（工具包 / 插件 / 下载包）" else "没有需要归档的闲置项")
            refreshToolkits()
        } else {
            home.toast(jsonErr(r))
        }
    }

    /** 清理可再生缓存（预览副本/旧任务快照/旧日志/超配额归档），不删工作区用户文件。 */
    fun cleanupStorage() = launchBusy("storage-cleanup") {
        val r = LinrenHttp.postJson(cfg, "/api/storage/cleanup", JSONObject(), 120_000)
        if (r.optBoolean("ok")) {
            val bytes = r.optLong("freedBytes", 0L)
            val n = r.optInt("actionCount", 0)
            val mb = bytes / (1024.0 * 1024.0)
            val txt = if (n > 0) {
                "已清理 $n 项可再生缓存，释放 " + (if (mb >= 1) "%.1f MB".format(mb) else "${bytes / 1024} KB")
            } else {
                "没有需要清理的缓存"
            }
            home.toast(txt)
            refreshToolkits()
        } else {
            home.toast(jsonErr(r))
        }
    }

    fun togglePluginAuto(id: String) = launchBusy("plugin-auto") {
        val p = plugins.firstOrNull { it.id == id } ?: return@launchBusy
        if (p.locked) {
            home.toast("插件已锁定，请先解锁再开启 AI 自动")
            return@launchBusy
        }
        val r = LinrenHttp.postJson(
            cfg, "/api/plugins/auto-toggle",
            JSONObject().apply { put("pluginId", id); put("auto", !p.auto) }, 15_000
        )
        if (r.optBoolean("ok")) {
            home.toast("AI 自动已" + (if (p.auto) "关闭" else "开启") + "（调用结束自动关闭临时态）")
        } else {
            home.toast(jsonErr(r))
        }
        refreshPlugins()
    }

    fun enablePlugin(id: String) = launchBusy("plugin-enable") {
        val r = LinrenHttp.postJson(
            cfg, "/api/plugins/enable",
            JSONObject().apply { put("pluginId", id); put("userConsent", true) }, 30_000
        )
        if (r.optBoolean("ok")) home.toast("插件已启用") else home.toast(jsonErr(r))
        refreshPlugins()
    }

    fun disablePlugin(id: String) = launchBusy("plugin-disable") {
        val r = LinrenHttp.postJson(cfg, "/api/plugins/disable", JSONObject().put("pluginId", id), 15_000)
        if (r.optBoolean("ok")) home.toast("插件已停用") else home.toast(jsonErr(r))
        refreshPlugins()
    }

    fun unlockPlugin(id: String) = launchBusy("plugin-unlock") {
        val r = LinrenHttp.postJson(cfg, "/api/plugins/unlock", JSONObject().put("pluginId", id), 15_000)
        if (r.optBoolean("ok")) home.toast("插件已解锁") else home.toast(jsonErr(r))
        refreshPlugins()
    }

    fun testPlugin(id: String) = launchBusy("plugin-test") {
        val p = plugins.firstOrNull { it.id == id } ?: return@launchBusy
        if (p.locked) {
            home.toast("插件已锁定，请先点击「解锁」")
            return@launchBusy
        }
        if (!p.enabled) {
            val e = LinrenHttp.postJson(
                cfg, "/api/plugins/enable",
                JSONObject().apply { put("pluginId", id); put("userConsent", true) }, 30_000
            )
            if (!e.optBoolean("ok")) {
                home.toast("启用失败：" + jsonErr(e))
                refreshPlugins()
                return@launchBusy
            }
        }
        val v = LinrenHttp.postJson(cfg, "/api/plugins/verify-link", JSONObject().put("pluginId", id), 20_000)
        if (v.optBoolean("ok")) {
            home.toast("测试完成 · 链路 " + v.optString("linkStatus").ifBlank { "ok" })
        } else {
            home.toast("测试失败：" + jsonErr(v))
        }
        refreshPlugins()
    }

    fun uninstallPlugin(id: String) = launchBusy("plugin-uninstall") {
        val p = plugins.firstOrNull { it.id == id }
        val verb = if (p?.bundled == true) "卸载" else "删除"
        val r = LinrenHttp.postJson(cfg, "/api/plugins/uninstall", JSONObject().put("pluginId", id), 20_000)
        if (r.optBoolean("ok")) {
            home.toast("已$verb" + (if (p?.bundled == true) "默认插件（可重新导入安装）" else "插件：${p?.title ?: id}"))
        } else {
            home.toast("${verb}失败：" + jsonErr(r))
        }
        refreshPlugins()
    }

    fun importPlugin(file: java.io.File?, name: String) {
        if (file == null) return
        if (importingPlugin) {
            home.toast("正在导入插件，请稍候")
            runCatching { file.delete() }
            return
        }
        if (file.length() <= 0L) {
            home.toast("空文件不可导入")
            runCatching { file.delete() }
            return
        }
        if (file.length() > 80L * 1024 * 1024) {
            home.toast("插件包超过 80MB 上限")
            runCatching { file.delete() }
            return
        }
        importingPlugin = true
        home.scope.launch {
            try {
                // 80MB 上限的插件包读盘 + Base64 编码放到 IO 线程，避免主线程卡顿/ANR
                val b64 = withContext(Dispatchers.IO) {
                    android.util.Base64.encodeToString(file.readBytes(), android.util.Base64.NO_WRAP)
                }
                val r = LinrenHttp.postJson(
                    cfg, "/api/plugins/import",
                    JSONObject().apply {
                        put("contentB64", b64)
                        put("name", LinrenUpload.safeName(name))
                        put("source", "user")
                    }, 120_000
                )
                if (r.optBoolean("ok")) {
                    val label = r.optString("displayName").ifBlank { r.optString("name").ifBlank { if (name.isNotBlank()) name else "插件" } }
                    home.toast("插件已导入：$label")
                } else {
                    home.toast("导入失败：" + jsonErr(r))
                }
                refreshPlugins()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                home.toast("导入失败：${e.message ?: "未知错误"}")
            } finally {
                importingPlugin = false
                runCatching { file.delete() }
            }
        }
    }

    // ------------------------------------------------------------------ 联网与 MCP（/api/ai-services）

    fun loadServices() {
        home.scope.launch {
            val r = runCatching { LinrenHttp.getJson(cfg, "/api/ai-services") }.getOrNull() ?: return@launch
            if (!r.optBoolean("ok")) return@launch
            val svc = r.optJSONObject("services") ?: JSONObject()
            val search = svc.optJSONObject("search") ?: JSONObject()
            val gh = svc.optJSONObject("github") ?: JSONObject()
            val mcp = svc.optJSONObject("mcp") ?: JSONObject()
            val servers = mcp.optJSONArray("servers") ?: JSONArray()
            services = ServicesConfig(
                searchOn = if (search.has("enabled")) search.optBoolean("enabled", true) else true,
                searchEndpoint = search.optString("endpoint"),
                githubToken = gh.optString("token"),
                githubPrefer = if (gh.has("prefer")) gh.optBoolean("prefer", true) else true,
                mcpJson = servers.toString(2),
                mcpEnabled = mcp.optBoolean("enabled", false),
                loaded = true,
            )
        }
    }

    fun saveServices(
        searchOn: Boolean,
        searchEndpoint: String,
        githubToken: String,
        githubPrefer: Boolean,
    ) = launchBusy("services-save") {
        val payload = JSONObject().apply {
            put("search", JSONObject().apply {
                put("enabled", searchOn)
                put("endpoint", searchEndpoint.trim())
                put("provider", "duckduckgo")
            })
            put("github", JSONObject().apply {
                put("enabled", true)
                put("token", githubToken.trim())
                put("prefer", githubPrefer)
            })
        }
        val r = LinrenHttp.postJson(cfg, "/api/ai-services", payload, 20_000)
        if (r.optBoolean("ok")) home.toast("联网配置已保存") else home.toast(jsonErr(r))
        loadServices()
    }

    // ------------------------------------------------------------------ 断点续跑 checkpoint（/api/tasks）

    fun refreshCheckpointStatus() {
        home.scope.launch {
            val st = runCatching { LinrenHttp.getJson(cfg, "/api/status") }.getOrNull()
            val policy = st?.optJSONObject("checkpointPolicy")
            checkpointPolicy = policy
            if (policy == null) {
                checkpointLoaded = true
                checkpointImplemented = false
                checkpointText = "未就绪"
                return@launch
            }
            val tb = runCatching { LinrenHttp.getJson(cfg, "/api/tasks") }.getOrNull()
            val arr = tb?.optJSONArray("tasks")
            val list = ArrayList<JSONObject>()
            if (arr != null) {
                for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { list.add(it) }
            }
            tasks = list
            val cp = list.firstOrNull { it.optString("checkpointId").isNotBlank() && !it.isNull("checkpointId") }
            val resumable = list.any { it.optBoolean("resumable") }
            val hb = policy.optInt("heartbeatSec", 30)
            checkpointLoaded = true
            checkpointImplemented = true
            checkpointText = when {
                cp != null -> "cp ${cp.optString("checkpointId").removePrefix("cp-")} · ${hb}s"
                resumable -> "可恢复 · 心跳 ${hb}s"
                else -> "空闲 · 心跳 ${hb}s"
            }
        }
    }

    fun toggleCheckpointQuick() = launchBusy("checkpoint") {
        if (checkpointPolicy == null) {
            home.toast("checkpoint 状态未就绪，请稍后重试")
            return@launchBusy
        }
        val list = tasks
        val resumable = list.firstOrNull { it.optBoolean("resumable") }
        val active = list.firstOrNull { it.optBoolean("running") || it.optBoolean("paused") }
        when {
            resumable != null -> {
                home.toast("检测到可恢复任务，正在按 checkpoint 恢复执行…")
                val tid = resumable.optString("taskId")
                val r = LinrenHttp.postJson(cfg, "/api/tasks/$tid/resume", JSONObject(), 25_000)
                if (!r.optBoolean("ok")) {
                    home.toast("checkpoint 操作失败：" + r.optString("error").ifBlank { r.optString("status").ifBlank { "unknown" } })
                }
            }
            active != null -> {
                home.toast("正在落盘当前任务 checkpoint…")
                val tid = active.optString("taskId")
                val r = LinrenHttp.postJson(cfg, "/api/tasks/$tid/checkpoint", JSONObject().put("reason", "settings_quick"), 25_000)
                if (!r.optBoolean("ok")) {
                    home.toast("checkpoint 操作失败：" + r.optString("error").ifBlank { r.optString("status").ifBlank { "unknown" } })
                }
            }
            else -> home.toast("当前没有运行中的任务，checkpoint 心跳待命")
        }
        refreshCheckpointStatus()
    }

    // ------------------------------------------------------------------ 诊断导出

    fun exportDiagnostics() {
        home.scope.launch {
            val sb = StringBuilder()
            sb.appendLine("LinRen 终端 v${BuildConfig.VERSION_NAME} 诊断日志")
            sb.appendLine("时间: " + SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(Date()))
            sb.appendLine(
                "设备: ${Build.MANUFACTURER} ${Build.MODEL} · Android ${Build.VERSION.RELEASE} (SDK ${Build.VERSION.SDK_INT}) · " +
                    Build.SUPPORTED_ABIS.joinToString(",")
            )
            sb.appendLine("端口: ${home.host.currentPort()}")
            val st = runCatching { LinrenHttp.getJson(cfg, "/api/status") }.getOrNull()
            sb.appendLine(
                "状态: guest=${home.statusGuest} agent=${home.statusAgent} http=${home.statusHttp}" +
                    (st?.optString("version")?.takeIf { it.isNotBlank() }?.let { " version=$it" } ?: "")
            )
            val rt = runCatching { LinrenHttp.getJson(cfg, "/api/runtime/status") }.getOrNull()
            rt?.optJSONObject("state")?.let { sb.appendLine("运行时: $it") }
            sb.appendLine(
                "插件(${plugins.size}): " + plugins.joinToString("; ") {
                    "${it.title}[state=${it.state},enabled=${it.enabled},auto=${it.auto},link=${it.linkStatus}]"
                }
            )
            val last = ManualResetHelper.readLastReset(home.host)
            if (!last.time.isNullOrBlank()) {
                sb.appendLine("上次重置: ${last.time} result=${last.result.orEmpty()} cleared=${last.cleared.orEmpty()} failed=${last.failed.orEmpty()}")
            }
            sb.appendLine("--- 最近命令输出 ---")
            home.cmdLines.takeLast(80).forEach { sb.appendLine(it.text) }
            val text = sb.toString()
            home.copyText(text, "诊断日志已复制（${text.length} 字符）")
        }
    }
}

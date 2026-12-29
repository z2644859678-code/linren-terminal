package com.linren.terminal

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

/**
 * 原生侧的 AI 配置快照（原 H5 的「AI 与模型配置」迁移到 Kotlin 存储）。
 *
 * 字段沿用 H5 的命名（baseUrl/apiUrl、taskPrompt/prompt 互为别名），
 * 三期起全部界面为原生页面，共用同一份配置，不再需要向 WebView 回填。
 */
data class LinrenAiConfig(
    val baseUrl: String = DEFAULT_BASE,
    val apiKey: String = "",
    val model: String = "",
    val models: List<String> = emptyList(),
    val prompt: String = "",
    val approvalMode: String = "always",
    val maxRounds: Int = 40,
    val maxInternalSteps: Int = 50,
    val maxToolSteps: Int = 80,
    val maxToolResultChars: Int = 8000,
    val contextBudgetTokens: Int = 32000,
    /** 单条 exec 脚本/命令的字符上限（设置区可调 8000–32000，默认 16000）。 */
    val maxCommandChars: Int = 16000,
    /** 同一轮并行执行的只读工具数（1–16，默认 8）。 */
    val maxParallelTools: Int = 8,
    /** 单轮模型最大输出 tokens（512–16384，默认 8192；被 length 截断时自动翻倍放宽）。 */
    val maxOutputTokens: Int = 8192,
    /** AI 执行方式：single=一轮一问（默认）/ batch=动态规划批量 / script=前置完整脚本。 */
    val execMode: String = "single",
    /** 工具结果压缩策略：smart=智能压缩（默认）/ max=极限压缩 / off=关闭。 */
    val resultCompress: String = "smart",
) {
    val configured: Boolean get() = apiKey.isNotBlank() && model.isNotBlank()

    companion object {
        const val DEFAULT_BASE = "https://api.siliconflow.cn/v1"
    }
}

/** 会话列表条目（对应 H5 session-store 的 sessions 记录）。 */
data class LinrenChatSession(
    val id: String,
    val title: String,
    val createdAt: Long,
    val updatedAt: Long,
    val pinned: Boolean = false,
)

/** 落盘的一条对话记录（只保留文本，卡片由实时流渲染）。 */
data class LinrenStoredMessage(
    val role: String,
    val text: String,
    val time: Long,
)

/**
 * 原生数据层：会话、历史、AI 配置、深度思考开关全部存在 SharedPreferences（JSON），
 * 不再依赖 WebView 的 localStorage / IndexedDB。
 */
class LinrenStore(context: Context) {
    private val prefs = context.applicationContext
        .getSharedPreferences("linren-native", Context.MODE_PRIVATE)

    // ------------------------------------------------------------------ AI 配置

    fun loadConfig(): LinrenAiConfig {
        val raw = prefs.getString(KEY_CONFIG, null)
        if (raw.isNullOrBlank()) return LinrenAiConfig()
        val o = runCatching { JSONObject(raw) }.getOrNull() ?: return LinrenAiConfig()
        // 1.0.44 一次性迁移：旧版默认回灌上限 4000 升级到新默认 8000（用户显式设过更小值也不迁移；迁移后新设 4000 不再被动改）
        val legacyLimits = !prefs.getBoolean(KEY_LIMITS_V1044, false)
        val models = ArrayList<String>()
        o.optJSONArray("models")?.let { arr ->
            for (i in 0 until arr.length()) {
                val id = arr.optString(i).trim()
                if (id.isNotEmpty() && id !in models) models.add(id)
            }
        }
        val parsed = LinrenAiConfig(
            baseUrl = o.optString("baseUrl").ifBlank { LinrenAiConfig.DEFAULT_BASE },
            apiKey = o.optString("apiKey"),
            model = o.optString("model"),
            models = models,
            prompt = o.optString("prompt"),
            approvalMode = o.optString("approvalMode").ifBlank { "always" },
            maxRounds = o.optInt("maxRounds", 40).let { if (it <= 0) 40 else it },
            maxInternalSteps = o.optInt("maxInternalSteps", 50).let { if (it <= 0) 50 else it },
            maxToolSteps = o.optInt("maxToolSteps", 80).let { if (it <= 0) 80 else it },
            maxToolResultChars = o.optInt("maxToolResultChars", 8000).let {
                if (it <= 0) 8000 else if (legacyLimits && it <= 4000) 8000 else it
            },
            contextBudgetTokens = o.optInt("contextBudgetTokens", 32000).let { if (it <= 0) 32000 else it },
            maxCommandChars = o.optInt("maxCommandChars", 16000).let { if (it <= 0) 16000 else it },
            maxParallelTools = o.optInt("maxParallelTools", 8).let { if (it <= 0) 8 else it },
            maxOutputTokens = o.optInt("maxOutputTokens", 8192).let { if (it <= 0) 8192 else it },
            execMode = o.optString("execMode").takeIf { it == "batch" || it == "script" } ?: "single",
            resultCompress = o.optString("resultCompress").takeIf { it == "max" || it == "off" } ?: "smart",
        )
        if (legacyLimits) prefs.edit().putBoolean(KEY_LIMITS_V1044, true).apply()
        return parsed
    }

    fun saveConfig(cfg: LinrenAiConfig) {
        val o = JSONObject().apply {
            put("baseUrl", cfg.baseUrl.trim())
            put("apiUrl", cfg.baseUrl.trim())
            put("apiKey", cfg.apiKey)
            put("model", cfg.model)
            put("models", JSONArray(cfg.models))
            put("prompt", cfg.prompt)
            put("taskPrompt", cfg.prompt)
            put("approvalMode", cfg.approvalMode)
            put("maxRounds", cfg.maxRounds)
            put("maxInternalSteps", cfg.maxInternalSteps)
            put("maxToolSteps", cfg.maxToolSteps)
            put("maxToolResultChars", cfg.maxToolResultChars)
            put("contextBudgetTokens", cfg.contextBudgetTokens)
            put("maxCommandChars", cfg.maxCommandChars)
            put("maxParallelTools", cfg.maxParallelTools)
            put("maxOutputTokens", cfg.maxOutputTokens)
            put("execMode", cfg.execMode)
            put("resultCompress", cfg.resultCompress)
        }
        prefs.edit().putString(KEY_CONFIG, o.toString()).apply()
    }

    // ------------------------------------------------------------------ 深度思考（按会话）

    fun deepThink(sid: String): Boolean = prefs.getBoolean("dt_$sid", false)

    fun setDeepThink(sid: String, on: Boolean) {
        prefs.edit().putBoolean("dt_$sid", on).apply()
    }

    // ------------------------------------------------------------------ 会话

    fun sessions(): List<LinrenChatSession> {
        ensureDefaultSession()
        val arr = runCatching { JSONArray(prefs.getString(KEY_SESSIONS, "[]")) }.getOrNull() ?: JSONArray()
        val out = ArrayList<LinrenChatSession>()
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            val id = o.optString("id").trim()
            if (id.isEmpty()) continue
            out.add(
                LinrenChatSession(
                    id = id,
                    title = o.optString("title").ifBlank { "新会话" },
                    createdAt = o.optLong("createdAt", 0L),
                    updatedAt = o.optLong("updatedAt", 0L),
                    pinned = o.optBoolean("pinned", false),
                )
            )
        }
        if (out.isEmpty()) {
            out.add(LinrenChatSession("default", "新会话", System.currentTimeMillis(), System.currentTimeMillis()))
            saveSessions(out)
        }
        return out
    }

    fun saveSessions(list: List<LinrenChatSession>) {
        val arr = JSONArray()
        list.forEach { s ->
            arr.put(JSONObject().apply {
                put("id", s.id)
                put("title", s.title)
                put("createdAt", s.createdAt)
                put("updatedAt", s.updatedAt)
                put("pinned", s.pinned)
            })
        }
        prefs.edit().putString(KEY_SESSIONS, arr.toString()).apply()
    }

    val activeSessionId: String
        get() {
            val sid = prefs.getString(KEY_ACTIVE, null).orEmpty()
            return if (sid.isNotBlank()) sid else "default"
        }

    fun setActiveSessionId(sid: String) {
        prefs.edit().putString(KEY_ACTIVE, sid).apply()
    }

    fun createSession(): LinrenChatSession {
        val now = System.currentTimeMillis()
        val sid = "s" + now.toString(36) + (100 + (now % 900)).toString()
        val s = LinrenChatSession(sid, "新会话", now, now)
        saveSessions(sessions() + s)
        setActiveSessionId(sid)
        return s
    }

    fun deleteSession(sid: String) {
        val list = sessions().filterNot { it.id == sid }
        saveSessions(list)
        prefs.edit().remove("t_$sid").remove("dt_$sid").remove("task_$sid").apply()
        if (activeSessionId == sid) {
            val fallback = list.firstOrNull() ?: LinrenChatSession(
                "default", "新会话", System.currentTimeMillis(), System.currentTimeMillis()
            )
            if (list.isEmpty()) saveSessions(listOf(fallback))
            setActiveSessionId(fallback.id)
        }
    }

    // ------------------------------------------------------------------ 对话记录

    fun messages(sid: String): List<LinrenStoredMessage> {
        val raw = prefs.getString("t_$sid", null) ?: return emptyList()
        val arr = runCatching { JSONArray(raw) }.getOrNull() ?: return emptyList()
        val out = ArrayList<LinrenStoredMessage>()
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            val text = o.optString("text")
            if (text.isEmpty()) continue
            out.add(
                LinrenStoredMessage(
                    role = o.optString("role").ifBlank { "assistant" },
                    text = text,
                    time = o.optLong("time", 0L),
                )
            )
        }
        return out
    }

    fun saveMessages(sid: String, list: List<LinrenStoredMessage>) {
        val arr = JSONArray()
        list.forEach { m ->
            if (m.text.isBlank()) return@forEach
            arr.put(JSONObject().apply {
                put("role", m.role)
                put("text", m.text)
                put("time", m.time)
            })
        }
        prefs.edit().putString("t_$sid", arr.toString()).apply()
    }

    // ------------------------------------------------------------------ 写入时长（/api/exec timeout）

    /** 自定义写入时长（秒）；0 表示未设置，走后端默认。 */
    fun execTimeoutSec(): Int? =
        prefs.getInt(KEY_TIMEOUT_SEC, 0).takeIf { it > 0 }

    fun execTimeoutUnlimited(): Boolean = prefs.getBoolean(KEY_TIMEOUT_UNLIMITED, false)

    fun setExecTimeout(sec: Int?, unlimited: Boolean) {
        val e = prefs.edit()
        if (sec != null && sec > 0) e.putInt(KEY_TIMEOUT_SEC, sec) else e.remove(KEY_TIMEOUT_SEC)
        if (unlimited) e.putBoolean(KEY_TIMEOUT_UNLIMITED, true) else e.remove(KEY_TIMEOUT_UNLIMITED)
        e.apply()
    }

    // ------------------------------------------------------------------ 未结束的 AI 任务（重启恢复，按会话）

    fun pendingTaskId(sid: String): String? =
        prefs.getString("task_$sid", null)?.takeIf { it.isNotBlank() }

    fun setPendingTaskId(sid: String, taskId: String) {
        prefs.edit().putString("task_$sid", taskId).apply()
    }

    fun clearPendingTaskId(sid: String) {
        prefs.edit().remove("task_$sid").apply()
    }

    private fun ensureDefaultSession() {
        if (!prefs.contains(KEY_SESSIONS)) {
            val now = System.currentTimeMillis()
            saveSessions(listOf(LinrenChatSession("default", "新会话", now, now)))
        }
    }

    companion object {
        private const val KEY_CONFIG = "ai_config"
        private const val KEY_SESSIONS = "sessions"
        private const val KEY_ACTIVE = "active_session"
        private const val KEY_TIMEOUT_SEC = "exec_timeout_sec"
        private const val KEY_TIMEOUT_UNLIMITED = "exec_timeout_unlimited"
        private const val KEY_LIMITS_V1044 = "limits_v1044_migrated"
    }
}

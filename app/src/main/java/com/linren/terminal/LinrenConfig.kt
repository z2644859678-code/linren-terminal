package com.linren.terminal

import org.json.JSONObject

/**
 * 原生页面所需的宿主配置快照：端口、本机 token 与「AI 配置」的模型信息。
 *
 * 早期 H5 把配置放在 localStorage（linren-terminal-v1 的 config，API Key 另存在
 * linren-key-vault-v1 里），原生侧拿不到，所以在打开原生页前由 MainActivity 通过
 * evaluateJavascript 读一次，序列化成 JSON 走 Intent 传进来。
 */
data class LinrenConfig(
    val port: Int,
    val token: String,
    val sessionId: String,
    val apiKey: String,
    val baseUrl: String,
    val model: String,
    val taskPrompt: String,
    val approvalMode: String,
    val maxRounds: Int,
    val maxInternalSteps: Int,
    val maxToolSteps: Int = 80,
    val maxToolResultChars: Int = 8000,
    val contextBudgetTokens: Int = 32000,
    val maxCommandChars: Int = 16000,
    val maxParallelTools: Int = 8,
    val maxOutputTokens: Int = 8192,
    /** AI 执行方式：single=一轮一问（默认）/ batch=动态规划批量 / script=前置完整脚本。 */
    val execMode: String = "single",
    /** 工具结果压缩策略：smart=智能压缩（默认）/ max=极限压缩 / off=关闭。 */
    val resultCompress: String = "smart",
    val deepThink: Boolean = false,
    /** 宿主手机屏幕参数（dp / 像素密度 / Android 版本），随对话下发，避免 AI 按桌面假设写页面。 */
    val screenWidthDp: Int = 0,
    val screenHeightDp: Int = 0,
    val densityDpi: Int = 0,
    val androidSdk: Int = 0,
) {
    val origin: String get() = "http://127.0.0.1:$port"

    fun toJson(): String = JSONObject().apply {
        put("port", port)
        put("token", token)
        put("sessionId", sessionId)
        put("apiKey", apiKey)
        put("baseUrl", baseUrl)
        put("model", model)
        put("taskPrompt", taskPrompt)
        put("approvalMode", approvalMode)
        put("maxRounds", maxRounds)
        put("maxInternalSteps", maxInternalSteps)
        put("maxToolSteps", maxToolSteps)
        put("maxToolResultChars", maxToolResultChars)
        put("contextBudgetTokens", contextBudgetTokens)
        put("maxCommandChars", maxCommandChars)
        put("maxParallelTools", maxParallelTools)
        put("maxOutputTokens", maxOutputTokens)
        put("execMode", execMode)
        put("resultCompress", resultCompress)
        put("deepThink", deepThink)
        put("screenWidthDp", screenWidthDp)
        put("screenHeightDp", screenHeightDp)
        put("densityDpi", densityDpi)
        put("androidSdk", androidSdk)
    }.toString()

    companion object {
        fun fromJson(raw: String?): LinrenConfig {
            val o = runCatching { JSONObject(raw ?: "{}") }.getOrElse { JSONObject() }
            return LinrenConfig(
                port = o.optInt("port", 8765),
                token = o.optString("token"),
                sessionId = o.optString("sessionId").ifBlank { "default" },
                apiKey = o.optString("apiKey"),
                baseUrl = o.optString("baseUrl"),
                model = o.optString("model"),
                taskPrompt = o.optString("taskPrompt"),
                approvalMode = o.optString("approvalMode").ifBlank { "always" },
                maxRounds = o.optInt("maxRounds", 40).let { if (it <= 0) 40 else it },
                maxInternalSteps = o.optInt("maxInternalSteps", 50).let { if (it <= 0) 50 else it },
                maxToolSteps = o.optInt("maxToolSteps", 80).let { if (it <= 0) 80 else it },
                maxToolResultChars = o.optInt("maxToolResultChars", 8000).let { if (it <= 0) 8000 else it },
                contextBudgetTokens = o.optInt("contextBudgetTokens", 32000).let { if (it <= 0) 32000 else it },
                maxCommandChars = o.optInt("maxCommandChars", 16000).let { if (it <= 0) 16000 else it },
                maxParallelTools = o.optInt("maxParallelTools", 8).let { if (it <= 0) 8 else it },
                maxOutputTokens = o.optInt("maxOutputTokens", 8192).let { if (it <= 0) 8192 else it },
                execMode = o.optString("execMode").takeIf { it == "batch" || it == "script" } ?: "single",
                resultCompress = o.optString("resultCompress").takeIf { it == "max" || it == "off" } ?: "smart",
                deepThink = o.optBoolean("deepThink", false),
                screenWidthDp = o.optInt("screenWidthDp", 0),
                screenHeightDp = o.optInt("screenHeightDp", 0),
                densityDpi = o.optInt("densityDpi", 0),
                androidSdk = o.optInt("androidSdk", 0),
            )
        }
    }
}

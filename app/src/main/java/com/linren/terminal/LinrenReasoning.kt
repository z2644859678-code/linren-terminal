package com.linren.terminal

/** 深度思考模型能力分类：与 H5 `ai-settings.js` 的 detectKind 同一套规则。 */
internal enum class ReasoningKind { REASONER, EFFORT }

/**
 * 深度思考（按会话开关）的模型识别与请求改写。
 * 规则对齐 H5：
 * - reasoner：含 reasoner、r1 标记、/think/ 或 think-；命中后原样（DeepSeek -chat 换 -reasoner），不注入 reasoning_effort；
 * - effort：模型末段含 o1/o3/o4，开启时注入 reasoning_effort=medium；
 * - 关闭时不改写模型、不注入。
 */
internal object LinrenReasoning {

    private val R1_REGEX = Regex("(^|[/\\-_:.])r1([/\\-_:.0-9]|$)")
    private val EFFORT_REGEX = Regex("(^|[-/.])(o[134])([-_.]|$)")

    fun detect(model: String): ReasoningKind? {
        val id = model.trim().lowercase()
        if (id.isEmpty()) return null
        if (id.contains("reasoner")) return ReasoningKind.REASONER
        if (R1_REGEX.containsMatchIn(id)) return ReasoningKind.REASONER
        if (id.contains("/think/") || id.contains("think-")) return ReasoningKind.REASONER
        val seg = id.substringAfterLast('/')
        if (EFFORT_REGEX.containsMatchIn(seg)) return ReasoningKind.EFFORT
        return null
    }

    fun supported(model: String): Boolean = detect(model) != null

    fun hint(model: String, on: Boolean): String = when {
        model.isBlank() -> "请先选择模型"
        !supported(model) -> "该模型不支持深度思考"
        on -> "已开启(推理模型)"
        else -> "可开启(推理模型)"
    }

    /** 深度思考开启时把模型 ID 切换为推理变体，并返回需要注入的 reasoning_effort（没有则 null）。 */
    fun effectiveModel(model: String, deepThink: Boolean): Pair<String, String?> {
        val id = model.trim()
        if (!deepThink || id.isEmpty()) return id to null
        return when (detect(id)) {
            ReasoningKind.EFFORT -> id to "medium"
            ReasoningKind.REASONER -> {
                val mapped = if (id.contains("deepseek", ignoreCase = true) &&
                    !id.contains("reasoner", ignoreCase = true) &&
                    id.contains("-chat", ignoreCase = true)
                ) id.replace("-chat", "-reasoner", ignoreCase = true) else id
                mapped to null
            }
            null -> {
                // H5 兜底：DeepSeek 对话模型开启深度思考时仍按 -chat -> -reasoner 切换
                if (id.contains("deepseek", ignoreCase = true) && id.contains("-chat", ignoreCase = true)) {
                    id.replace("-chat", "-reasoner", ignoreCase = true) to null
                } else {
                    id to null
                }
            }
        }
    }
}

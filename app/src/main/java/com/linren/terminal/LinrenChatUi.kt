package com.linren.terminal

import android.content.Context
import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.ai.elements.core.chat.ChatController
import dev.ai.elements.core.chat.InputRequest
import dev.ai.elements.core.chat.InputResponse
import dev.ai.elements.core.chat.ToolDecision
import dev.ai.elements.core.model.ChatStatus
import dev.ai.elements.core.model.DataPart
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.ToolPart
import dev.ai.elements.core.model.ToolState
import dev.ai.elements.ui.chat.AiElementsRenderers
import dev.ai.elements.ui.chat.Conversation
import dev.ai.elements.ui.chat.DataRenderer
import dev.ai.elements.ui.chat.LocalAiElementsRenderers
import dev.ai.elements.ui.chat.Plan
import dev.ai.elements.ui.chat.PromptInput
import dev.ai.elements.ui.chat.StepStatus
import dev.ai.elements.ui.chat.ToolRenderer
import dev.ai.elements.ui.chat.WorkflowStep
import dev.ai.elements.ui.code.Artifact
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiElementStyles
import dev.ai.elements.ui.theme.AiElementsTheme
import dev.ai.elements.ui.theme.LocalAiElementStyle
import dev.ai.elements.ui.theme.ProvideAiElementStyle
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put
import org.json.JSONObject
import java.io.File

/**
 * 原生对话 UI 组件库（复用自早期 ChatActivity 对话页，入口类已删除）：
 * 主屏 LinrenHome 与本文件共享同一套 ai-elements 渲染器、任务小格、提问/审批气泡面板与产物卡。
 *
 * 交互约定：
 * - 不再用弹窗/底部面板：需要你决定的提问、审批直接以「气泡面板」贴在输入框上方。
 *   提问的每个候选项单独一个气泡、竖向排列；单选题点气泡即作答，多选题勾选后统一发送。
 * - 输入框永远可输入：等待提问时输入的文字作为自由回答发回（不必从 AI 的选项里挑）；
 *   等待审批时输入的文字表示“不执行这个操作，改按我说的来”。
 * - 输入框里的按钮永远只负责发送，不再变形成停止；AI 运行/等待期间，输入框上方有一条
 *   任务小格，右侧的「终止」是唯一能中止本轮任务的按钮。
 */
/** 与 Linren 主界面同一套配色：纯黑底、#1c1d1f 卡片、#2563eb 主色，替换 Material You 动态取色。 */
internal val LinrenDarkColors = darkColorScheme(
    primary = Color(0xFF2563EB),
    onPrimary = Color(0xFFFFFFFF),
    primaryContainer = Color(0xFF152033),
    onPrimaryContainer = Color(0xFFCFE3FF),
    inversePrimary = Color(0xFF93C5FD),
    secondary = Color(0xFF3B82F6),
    onSecondary = Color(0xFFFFFFFF),
    secondaryContainer = Color(0xFF1C1D1F),
    onSecondaryContainer = Color(0xFFE5E7EB),
    tertiary = Color(0xFF60A5FA),
    onTertiary = Color(0xFF04101F),
    tertiaryContainer = Color(0xFF152033),
    onTertiaryContainer = Color(0xFFCFE3FF),
    background = Color(0xFF000000),
    onBackground = Color(0xFFEDEDED),
    surface = Color(0xFF000000),
    onSurface = Color(0xFFF4F4F5),
    surfaceVariant = Color(0xFF1C1D1F),
    onSurfaceVariant = Color(0xFFA1A1AA),
    surfaceTint = Color(0xFF2563EB),
    inverseSurface = Color(0xFFEDEDED),
    inverseOnSurface = Color(0xFF1C1D1F),
    error = Color(0xFFEF4444),
    onError = Color(0xFFFFFFFF),
    errorContainer = Color(0xFF7F1D1D),
    onErrorContainer = Color(0xFFFECACA),
    outline = Color(0xFF3F4248),
    outlineVariant = Color(0xFF2B2C2F),
    scrim = Color(0xFF000000),
    surfaceBright = Color(0xFF1C1D1F),
    surfaceDim = Color(0xFF000000),
    surfaceContainerLowest = Color(0xFF0E0F10),
    surfaceContainerLow = Color(0xFF141517),
    surfaceContainer = Color(0xFF18191B),
    surfaceContainerHigh = Color(0xFF1C1D1F),
    surfaceContainerHighest = Color(0xFF232428),
)

// ---------------------------------------------------------------------------- 任务小格（唯一的停止入口）

@Composable
internal fun TaskStrip(
    text: String,
    onStop: () -> Unit,
    onView: (() -> Unit)? = null,
    onThink: (() -> Unit)? = null,
) {
    Surface(
        color = MaterialTheme.colorScheme.surfaceContainerHigh,
        shape = RoundedCornerShape(16.dp),
        modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 4.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(start = 12.dp, end = 6.dp, top = 5.dp, bottom = 5.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Box(
                Modifier
                    .size(8.dp)
                    .clip(CircleShape)
                    .background(MaterialTheme.colorScheme.primary),
            )
            Text(
                text = text,
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurface,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (onView != null) {
                TextButton(onClick = onView, contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp)) {
                    Text("查看", style = MaterialTheme.typography.labelSmall)
                }
            }
            if (onThink != null) {
                TextButton(onClick = onThink, contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp)) {
                    Text("思考过程", style = MaterialTheme.typography.labelSmall)
                }
            }
            Button(
                onClick = onStop,
                shape = RoundedCornerShape(999.dp),
                contentPadding = PaddingValues(horizontal = 14.dp, vertical = 0.dp),
                colors = ButtonDefaults.buttonColors(
                    containerColor = MaterialTheme.colorScheme.errorContainer,
                    contentColor = MaterialTheme.colorScheme.onErrorContainer,
                ),
                modifier = Modifier.heightIn(min = 32.dp).testTag("task-stop-button"),
            ) {
                Text("暂停", style = MaterialTheme.typography.labelMedium)
            }
        }
    }
}

// ---------------------------------------------------------------------------- 提问气泡面板

internal data class QuestionField(
    val id: String,
    val title: String,
    val options: List<String>,
    val multi: Boolean,
)

@Composable
internal fun QuestionBubblePanel(request: InputRequest, controller: ChatController) {
    var sent by remember(request.id) { mutableStateOf(false) }
    val fields = remember(request.schema) { parseQuestionFields(request.schema) }
    val selections = remember(request.id) { mutableStateMapOf<String, Set<String>>() }

    fun reply(values: JsonObject) {
        if (sent) return
        sent = true
        controller.respondToInput(request.id, InputResponse.Accept(values))
    }

    val choiceFields = fields.filter { it.options.isNotEmpty() }
    val readyToSubmit = choiceFields.isNotEmpty() && choiceFields.all { !selections[it.id].isNullOrEmpty() }

    fun submitSelection() {
        if (!readyToSubmit) return
        val values = buildJsonObject {
            fields.forEach { field ->
                val picked = selections[field.id].orEmpty()
                if (picked.isEmpty()) return@forEach
                if (field.multi) {
                    put(field.id, buildJsonArray { picked.forEach { add(JsonPrimitive(it)) } })
                } else {
                    put(field.id, JsonPrimitive(picked.first()))
                }
            }
        }
        reply(values)
    }

    Surface(
        color = MaterialTheme.colorScheme.surfaceContainerLow,
        shape = RoundedCornerShape(20.dp),
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 8.dp, vertical = 4.dp),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(max = 300.dp)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 14.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = "AI 想问你",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.primary,
            )
            if (request.message.isNotBlank()) {
                Text(
                    text = request.message,
                    style = MaterialTheme.typography.titleSmall,
                    color = MaterialTheme.colorScheme.onSurface,
                )
            }
            if (fields.isEmpty()) {
                Text(
                    text = "直接在下方输入框写下你的回答并发送即可。",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            fields.forEach { field ->
                val showTitle = fields.size > 1 || (field.title.isNotBlank() && field.title != request.message)
                if (showTitle) {
                    Text(
                        text = if (field.multi) "${field.title}（可多选）" else field.title,
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.Medium,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                }
                if (field.options.isEmpty()) {
                    Text(
                        text = "直接在下方输入框输入回答即可。",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        field.options.forEach { option ->
                            val picked = selections[field.id].orEmpty()
                            val selected = option in picked
                            val singleAndAlone = !field.multi && fields.size == 1
                            Surface(
                                color = if (selected) {
                                    MaterialTheme.colorScheme.primaryContainer
                                } else {
                                    MaterialTheme.colorScheme.surfaceContainerHighest
                                },
                                contentColor = if (selected) {
                                    MaterialTheme.colorScheme.onPrimaryContainer
                                } else {
                                    MaterialTheme.colorScheme.onSurface
                                },
                                shape = RoundedCornerShape(18.dp),
                                border = BorderStroke(
                                    1.dp,
                                    if (selected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outlineVariant,
                                ),
                                modifier = Modifier
                                    .widthIn(max = 340.dp)
                                    .clip(RoundedCornerShape(18.dp))
                                    .clickable(enabled = !sent) {
                                        if (sent) return@clickable
                                        if (singleAndAlone) {
                                            // 单选且只有这一题：点击气泡就是作答，不再多一步确认
                                            reply(buildJsonObject { put(field.id, JsonPrimitive(option)) })
                                        } else {
                                            val next = when {
                                                field.multi -> if (selected) picked - option else picked + option
                                                else -> if (selected) emptySet() else setOf(option)
                                            }
                                            selections[field.id] = next
                                        }
                                    },
                            ) {
                                Row(
                                    modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Text(option, style = MaterialTheme.typography.bodyMedium)
                                    if (selected && field.multi) {
                                        Text(
                                            text = "已选",
                                            style = MaterialTheme.typography.labelSmall,
                                            color = MaterialTheme.colorScheme.primary,
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (fields.size > 1 || fields.any { it.multi }) {
                    Button(
                        onClick = { submitSelection() },
                        enabled = !sent && readyToSubmit,
                        shape = RoundedCornerShape(999.dp),
                    ) { Text("发送回答") }
                }
                TextButton(
                    onClick = {
                        if (!sent) {
                            sent = true
                            controller.respondToInput(request.id, InputResponse.Decline)
                        }
                    },
                    enabled = !sent,
                ) { Text("暂不回答") }
            }
            Text(
                text = "也可以不选：直接在下方输入框写下你的回答发送，AI 会按你说的继续。",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

// ---------------------------------------------------------------------------- 审批气泡面板

@Composable
internal fun ApprovalBubblePanel(part: ToolPart, controller: ChatController) {
    var decided by remember(part.id) { mutableStateOf(false) }
    val input = remember(part.input) { parseObject(part.input) }

    fun decide(approved: Boolean) {
        if (decided) return
        decided = true
        controller.respondToApproval(part.id, ToolDecision(approved))
    }

    Surface(
        color = MaterialTheme.colorScheme.surfaceContainerLow,
        shape = RoundedCornerShape(20.dp),
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 8.dp, vertical = 4.dp),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = "AI 需要你确认",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.primary,
            )
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(max = 170.dp)
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                if (part.name == "plan") {
                    Text(
                        text = jsonText(input, "title") ?: "执行计划",
                        style = MaterialTheme.typography.titleSmall,
                    )
                    jsonText(input, "summary")?.let {
                        Text(it, style = MaterialTheme.typography.bodySmall)
                    }
                    val steps = (input["steps"] as? JsonArray)
                        ?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull }
                        .orEmpty()
                    steps.forEachIndexed { index, step ->
                        Row(Modifier.fillMaxWidth()) {
                            Text(
                                "${index + 1}.",
                                style = MaterialTheme.typography.bodySmall,
                                fontFamily = FontFamily.Monospace,
                                modifier = Modifier.width(22.dp),
                            )
                            Text(step, style = MaterialTheme.typography.bodySmall)
                        }
                    }
                } else {
                    val cmd = jsonText(input, "cmd")
                    val purpose = jsonText(input, "purpose")
                    Text(
                        text = purpose ?: if (part.name == "exec") "执行命令" else part.name,
                        style = MaterialTheme.typography.titleSmall,
                    )
                    Text(
                        text = if (part.name == "exec") "允许执行这条命令？" else "允许调用该操作？",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Surface(
                        color = MaterialTheme.colorScheme.surfaceContainerHighest,
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(
                            text = cmd ?: input.toString(),
                            style = MaterialTheme.typography.bodySmall,
                            fontFamily = FontFamily.Monospace,
                            modifier = Modifier.padding(10.dp),
                        )
                    }
                }
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                OutlinedButton(
                    onClick = { decide(false) },
                    enabled = !decided,
                    shape = RoundedCornerShape(999.dp),
                    modifier = Modifier.weight(1f),
                ) { Text("拒绝") }
                Button(
                    onClick = { decide(true) },
                    enabled = !decided,
                    shape = RoundedCornerShape(999.dp),
                    modifier = Modifier.weight(1f),
                ) { Text("允许") }
            }
            Text(
                text = "也可以不点这里：直接在下方输入框写下你的想法并发送，本次操作不会执行，会按你说的继续。",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

// ---------------------------------------------------------------------------- 工具

internal fun parseQuestionFields(schema: JsonObject?): List<QuestionField> {
    val properties = schema?.get("properties") as? JsonObject ?: return emptyList()
    return properties.mapNotNull { (id, element) ->
        val obj = element as? JsonObject ?: return@mapNotNull null
        val title = (obj["title"] as? JsonPrimitive)?.contentOrNull?.takeIf { it.isNotBlank() } ?: id
        val multi = (obj["type"] as? JsonPrimitive)?.contentOrNull == "array"
        val optionContainer = if (multi) obj["items"] as? JsonObject else obj
        val options = (optionContainer?.get("enum") as? JsonArray)
            ?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.takeIf { v -> v.isNotBlank() } }
            .orEmpty()
        QuestionField(id = id, title = title, options = options, multi = multi)
    }
}

internal fun lastPendingApproval(messages: List<Message>): ToolPart? {
    for (message in messages.asReversed()) {
        for (part in message.parts.asReversed()) {
            if (part is ToolPart && part.state == ToolState.APPROVAL_REQUESTED) return part
        }
    }
    return null
}

internal fun parseObject(raw: String): JsonObject =
    runCatching { Json.parseToJsonElement(raw) }.getOrNull() as? JsonObject ?: JsonObject(emptyMap())

internal fun jsonText(input: JsonObject, key: String): String? =
    (input[key] as? JsonPrimitive)?.contentOrNull?.trim()?.takeIf { it.isNotEmpty() }

// ---------------------------------------------------------------------------- 卡片渲染扩展（产物卡 / 计划卡 / 审批摘要）

/**
 * 给 ai-elements 的消息流注册 Linren 专属渲染：
 * - `data-artifact` → 产物卡（[Artifact]），带「保存到手机」入口；
 * - `tool=plan` → 计划卡（[Plan]），按审批/执行状态推进步骤状态；
 * - 审批中的工具卡 → 只读摘要卡（真正的允许/拒绝按钮在输入框上方的气泡面板里）。
 */
/** 预览入口：产物卡上的「预览」按钮通过它调用主页的 openPreview(rel, dest)。 */
internal val LocalPreviewOpener = staticCompositionLocalOf<((String, String) -> Unit)?> { null }

@Composable
internal fun LinrenRenderers(
    cfg: LinrenConfig,
    onPreview: ((String, String) -> Unit)? = null,
    content: @Composable () -> Unit,
) {
    val renderers = remember(cfg.sessionId) {
        AiElementsRenderers(
            tools = mapOf(
                "plan" to ToolRenderer { part, _ -> PlanToolCard(part) },
            ),
            data = mapOf(
                "artifact" to DataRenderer { part -> ArtifactCard(part = part, sessionId = cfg.sessionId) },
            ),
            tool = { part ->
                if (part.state == ToolState.APPROVAL_REQUESTED) {
                    ToolRenderer { pending, _ -> ApprovalSummaryCard(pending) }
                } else {
                    null
                }
            },
        )
    }
    CompositionLocalProvider(
        LocalAiElementsRenderers provides renderers,
        LocalPreviewOpener provides onPreview,
        content = content,
    )
}

@Composable
internal fun ApprovalSummaryCard(part: ToolPart) {
    val input = remember(part.input) { parseObject(part.input) }
    val purpose = jsonText(input, "purpose")
    val cmd = jsonText(input, "cmd")
    val style = LocalAiElementStyle.current[AiElementSlot.Approval]
    val scheme = MaterialTheme.colorScheme
    Surface(
        color = style?.containerColor ?: scheme.surfaceContainerHighest,
        contentColor = style?.contentColor ?: scheme.onSurface,
        shape = style?.shape ?: RoundedCornerShape(18.dp),
        border = style?.border ?: BorderStroke(1.dp, scheme.outlineVariant),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Box(Modifier.size(8.dp).clip(CircleShape).background(scheme.primary))
                Text("等待你确认", style = MaterialTheme.typography.labelMedium, color = scheme.primary)
                Text(part.name, style = MaterialTheme.typography.labelSmall, color = scheme.onSurfaceVariant)
            }
            Text(
                text = purpose ?: if (part.name == "exec") "执行命令" else part.name,
                style = MaterialTheme.typography.titleSmall,
            )
            Surface(
                color = scheme.surfaceContainerHighest,
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(
                    text = if (cmd != null) "$ $cmd" else runCatching { JSONObject(part.input).toString(2) }.getOrElse { part.input },
                    style = MaterialTheme.typography.bodySmall,
                    fontFamily = FontFamily.Monospace,
                    modifier = Modifier.padding(10.dp),
                )
            }
            Text(
                text = "请在输入框上方的确认气泡里选择「允许 / 拒绝」，或直接输入你的想法。",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
internal fun PlanToolCard(part: ToolPart) {
    val input = remember(part.input) { parseObject(part.input) }
    val title = jsonText(input, "title") ?: part.title ?: "执行计划"
    val summary = jsonText(input, "summary").orEmpty()
    val labels = remember(input) {
        (input["steps"] as? JsonArray)
            ?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.trim()?.takeIf { v -> v.isNotEmpty() } }
            .orEmpty()
    }
    val denied = part.state == ToolState.OUTPUT_DENIED
    val interrupted = part.state == ToolState.OUTPUT_ERROR
    val running = part.state == ToolState.INPUT_AVAILABLE
    val done = part.state == ToolState.OUTPUT_AVAILABLE
    val steps = labels.mapIndexed { index, label ->
        WorkflowStep(
            label = label,
            status = when {
                denied -> StepStatus.PENDING
                done -> StepStatus.COMPLETE
                running -> if (index == 0) StepStatus.ACTIVE else StepStatus.PENDING
                else -> StepStatus.PENDING
            },
        )
    }
    Plan(
        title = when {
            denied -> "$title（已取消）"
            interrupted -> "$title（已中断）"
            else -> title
        },
        description = summary,
        steps = steps,
        streaming = running,
        stateKey = part.id,
    )
}

@Composable
internal fun ArtifactCard(part: DataPart, sessionId: String) {
    val data = part.data as? JsonObject ?: return
    val rel = (data["rel"] as? JsonPrimitive)?.contentOrNull.orEmpty()
    val dest = (data["dest"] as? JsonPrimitive)?.contentOrNull?.ifBlank { "work" } ?: "work"
    val name = (data["name"] as? JsonPrimitive)?.contentOrNull?.ifBlank { rel.substringAfterLast('/') } ?: "产物"
    val kind = (data["kind"] as? JsonPrimitive)?.contentOrNull.orEmpty()
    val size = (data["size"] as? JsonPrimitive)?.contentOrNull?.toLongOrNull() ?: 0L
    val context = LocalContext.current
    var status by remember(part.id) { mutableStateOf("") }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("*/*")) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        status = "正在保存…"
        runCatching {
            val src = artifactFile(context, sessionId, rel, dest)
                ?: error("路径非法或文件不存在")
            if (!src.isFile) error("文件不存在")
            if (src.length() > 80L * 1024 * 1024) error("文件过大（超过 80 MB）")
            context.contentResolver.openOutputStream(uri)?.use { out ->
                src.inputStream().use { input -> input.copyTo(out) }
            } ?: error("无法写入目标位置")
        }.onSuccess {
            status = "已保存到手机"
        }.onFailure {
            status = "保存失败：${it.message ?: "未知错误"}"
        }
    }
    val sizeText = if (size > 0) " · ${formatSize(size)}" else ""
    val displayPath = if (rel.startsWith("root/.linren/")) name else "$dest/$rel"
    val lower = (if (rel.isNotBlank()) rel else name).lowercase()
    val previewable = lower.endsWith(".html") || lower.endsWith(".htm") || kind == "html"
    val openPreview = LocalPreviewOpener.current
    Artifact(
        title = if (kind == "apk") "APK 已生成" else "文件已生成",
        description = "$displayPath$sizeText",
        actions = {
            if (previewable && openPreview != null) {
                Button(
                    onClick = { openPreview(rel, dest) },
                    enabled = rel.isNotBlank(),
                    shape = RoundedCornerShape(999.dp),
                ) { Text("预览") }
                Spacer(Modifier.width(6.dp))
            }
            Button(
                onClick = { launcher.launch(name) },
                enabled = rel.isNotBlank(),
                shape = RoundedCornerShape(999.dp),
            ) { Text("保存") }
        },
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(name, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
            if (status.isNotBlank()) {
                Text(status, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

internal fun artifactFile(context: Context, sessionId: String, rel: String, dest: String): File? {
    val safe = rel.trim().trimStart('/').replace('\\', '/')
    if (safe.isEmpty() || safe.contains("..") || safe.contains("//")) return null
    val sub = when (dest) {
        "work", "inbox", "preview" -> dest
        else -> return null
    }
    val sid = sessionId.replace(Regex("[^A-Za-z0-9_.-]"), "").take(64)
    // 新布局 {sessions}/<sid>/{work,inbox,preview}；旧布局 {sub}/sessions/<sid>/{sub} 仍兜底
    val newRel = if (sid.isNotEmpty() && sid != "default")
        "root/root/.linren/sessions/$sid/$sub" else "root/root/.linren/$sub"
    val oldRel = if (sid.isNotEmpty() && sid != "default")
        "root/root/.linren/$sub/sessions/$sid/$sub" else newRel
    // artifacts 里 preview 事件的 rel 可能是 guest 绝对路径的变体（root/.linren/...）：
    // 直接按 guest 根拼，其他情况按工作区根拼。
    val candidates = listOf(
        File(context.filesDir, "$newRel/$safe"),
        File(context.filesDir, "$oldRel/$safe"),
        File(context.filesDir, "root/$safe"),
    )
    return candidates.firstOrNull { it.isFile } ?: candidates.first()
}

internal fun formatSize(bytes: Long): String = when {
    bytes >= 1024L * 1024L -> String.format("%.1f MB", bytes / 1024.0 / 1024.0)
    bytes >= 1024L -> String.format("%.1f KB", bytes / 1024.0)
    else -> "$bytes B"
}

/** 当前这一轮最近一条任务进度卡（data-plan，id 以 progress- 开头）。 */
internal fun latestProgress(messages: List<Message>): Pair<String, String>? {
    val last = messages.lastOrNull { it.role == Role.ASSISTANT } ?: return null
    for (part in last.parts.asReversed()) {
        if (part is DataPart && part.id.startsWith("progress-")) {
            val data = part.data as? JsonObject ?: continue
            val title = (data["title"] as? JsonPrimitive)?.contentOrNull.orEmpty()
            val description = (data["description"] as? JsonPrimitive)?.contentOrNull.orEmpty()
            return title to description
        }
    }
    return null
}

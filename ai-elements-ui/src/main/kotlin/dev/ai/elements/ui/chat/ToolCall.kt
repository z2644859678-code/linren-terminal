package dev.ai.elements.ui.chat

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.ExperimentalMaterial3ExpressiveApi
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.LoadingIndicator
import androidx.compose.material3.MaterialShapes
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.contentColorFor
import androidx.compose.material3.toShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.ai.elements.core.chat.ToolDecision
import dev.ai.elements.core.model.ToolCategory
import dev.ai.elements.core.model.ToolKind
import dev.ai.elements.core.model.ToolPart
import dev.ai.elements.core.model.ToolState
import dev.ai.elements.ui.R
import dev.ai.elements.ui.code.AnsiText
import dev.ai.elements.ui.icons.AiIcons
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiSize
import dev.ai.elements.ui.theme.AiSurfaceStyle
import dev.ai.elements.ui.theme.LocalAiElementStyle
import dev.ai.elements.ui.theme.AiSpacing
import dev.ai.elements.ui.theme.AiType
import dev.ai.elements.ui.theme.LocalCodeFontFamily
import dev.ai.elements.ui.theme.fadingHorizontalScroll
import dev.ai.elements.ui.theme.isDark
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement

/**
 * A tool invocation card (AI Elements `<Tool>`): tool name, a status pill, and
 * an expandable section with the JSON input and the output / error. While the
 * call awaits approval it shows a [Confirmation] with approve / deny actions.
 *
 * @param onApproval legacy yes/no callback.
 * @param onDecision full decision callback; takes precedence over [onApproval].
 * Both callbacks null makes the card read-only.
 */
@OptIn(ExperimentalMaterial3ExpressiveApi::class)
@Composable
fun ToolCall(
    part: ToolPart,
    modifier: Modifier = Modifier,
    onApproval: ((Boolean) -> Unit)? = null,
    onDecision: ((ToolDecision) -> Unit)? = LocalToolDecision.current?.let { cb -> { decision -> cb(part.id, decision) } },
) {
    ToolCallContent(part, modifier, onApproval, onDecision, inspect = false)
}

/** Never mount the editable approval form or inherit a decision from the parent composition. */
@Composable
internal fun InspectTool(part: ToolPart, modifier: Modifier, focused: Boolean = false) {
    ToolCallContent(part, modifier, null, null, inspect = true, focused = focused)
}

@OptIn(ExperimentalMaterial3ExpressiveApi::class)
@Composable
private fun ToolCallContent(
    part: ToolPart,
    modifier: Modifier,
    onApproval: ((Boolean) -> Unit)?,
    onDecision: ((ToolDecision) -> Unit)?,
    inspect: Boolean,
    focused: Boolean = false,
) {
    val decide = onDecision ?: onApproval?.let { cb -> { decision: ToolDecision -> cb(decision.approved) } }
    var open by rememberSaveable(part.id, focused) { mutableStateOf(focused) }
    val scheme = MaterialTheme.colorScheme

    val summary = if (inspect || part.state == ToolState.APPROVAL_REQUESTED) null
        else LocalToolSummary.current?.invoke(part)
    val heading = if (summary == null) part else part.copy(title = summary.label)
    val brief = when {
        open || part.state == ToolState.APPROVAL_REQUESTED -> ""
        summary != null -> summary.detail
        else -> subtitle(part)
    }
    val slot = if (part.state == ToolState.APPROVAL_REQUESTED) AiElementSlot.Approval else AiElementSlot.Tool
    val style = LocalAiElementStyle.current[slot]
    val background = style?.containerColor ?: scheme.surfaceContainerLow
    val expansion = stringResource(if (open) R.string.ai_expanded else R.string.ai_collapsed)
    Surface(
        onClick = { open = !open },
        color = background,
        contentColor = style?.contentColor ?: contentColorFor(background),
        shape = style?.shape ?: MaterialTheme.shapes.medium,
        border = style?.border,
        shadowElevation = style?.shadowElevation ?: 0.dp,
        modifier = modifier.fillMaxWidth().semantics { stateDescription = expansion }.testTag("tool-${part.name}"),
    ) {
        Column(Modifier.padding(horizontal = 12.dp, vertical = 8.dp)) {
            if (style != null) {
                StyledTraceHeader(
                    style, part.icon, if (open) 180f else 0f,
                    toggleLabel = stringResource(if (open) R.string.ai_collapse else R.string.ai_expand),
                    status = part.state,
                    title = { ToolTitle(heading) },
                ) {
                    Text(
                        brief, style = AiType.small.copy(fontFamily = LocalCodeFontFamily.current),
                        color = style.supportingColor, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    )
                }
            } else {
                TraceHeader(8.dp, Modifier.heightIn(min = 24.dp)) {
                    // What kind of tool: a skill, a provider's (e.g. an MCP server's), or a plain function.
                    Icon(part.icon, null, Modifier.size(16.dp), scheme.onSurfaceVariant)
                    ToolTitle(heading)
                    Text(
                        text = brief,
                        style = AiType.small.copy(fontFamily = LocalCodeFontFamily.current),
                        color = scheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    StatusPill(part.state)
                    Icon(
                        AiIcons.ExpandMore,
                        contentDescription = if (open) stringResource(R.string.ai_collapse) else stringResource(R.string.ai_expand),
                        tint = scheme.onSurfaceVariant,
                        modifier = Modifier.size(18.dp).rotate(if (open) 180f else 0f),
                    )
                }
            }
            if (!inspect && part.state == ToolState.APPROVAL_REQUESTED) {
                HorizontalDivider(Modifier.padding(top = 8.dp), color = scheme.outlineVariant.copy(alpha = 0.5f))
                ConfirmationContent(
                    title = stringResource(R.string.ai_allow_tool, part.displayName),
                    description = part.input.compactJson().ifBlank { stringResource(R.string.ai_no_arguments) },
                    onApprove = decide?.let { { it(ToolDecision(true)) } },
                    onDeny = decide?.let { { it(ToolDecision(false)) } },
                    modifier = Modifier.padding(top = 8.dp),
                    input = part.input.takeIf { part.approvalAnswers.editInput },
                    withReason = part.approvalAnswers.reason,
                    onDecide = onDecision,
                )
            }
            AnimatedVisibility(
                visible = open,
                enter = expandVertically(MaterialTheme.motionScheme.defaultSpatialSpec()) + fadeIn(),
                exit = shrinkVertically(MaterialTheme.motionScheme.fastSpatialSpec()) + fadeOut(),
            ) {
                Column(Modifier.padding(top = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    val labelColor = style?.supportingColor ?: scheme.onSurfaceVariant
                    Section(stringResource(R.string.ai_tool_input), part.input.prettyJson().ifBlank { "{}" }, labelColor)
                    when {
                        part.state == ToolState.OUTPUT_DENIED -> Section(
                            stringResource(R.string.ai_tool_output), stringResource(R.string.ai_denied_by_user), labelColor, scheme.error,
                        )
                        part.errorText != null -> Section(stringResource(R.string.ai_tool_error), part.errorText!!, labelColor, scheme.error)
                        part.output != null && AnsiText.isTerminalOutput(part.output!!) ->
                            TerminalSection(stringResource(R.string.ai_tool_output), part.output!!, labelColor)
                        part.output != null -> Section(stringResource(R.string.ai_tool_output), part.output!!.prettyJson(), labelColor)
                    }
                    if (!inspect && part.state == ToolState.OUTPUT_AVAILABLE && !part.preliminary &&
                        part.errorText == null && part.output != null) {
                        LocalToolResultActions.current[part.name]?.Render(part)
                    }
                }
            }
        }
    }
}

/** Keep the chevron and state accessible even when a long name forces the status to wrap. */
@Composable
internal fun StyledTraceHeader(
    style: AiSurfaceStyle,
    icon: ImageVector,
    rotation: Float,
    toggleLabel: String?,
    modifier: Modifier = Modifier,
    status: ToolState? = null,
    title: @Composable () -> Unit,
    supporting: @Composable () -> Unit,
) {
    TraceHeader(AiSpacing.s, modifier.fillMaxWidth().heightIn(min = 36.dp)) {
        val glyph = if (style.decorated) {
            Modifier.background(style.accentColor.copy(alpha = 0.10f), style.shape).padding(7.dp)
        } else Modifier
        Icon(icon, null, glyph.size(18.dp), style.accentColor)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(AiSpacing.m), itemVerticalAlignment = Alignment.CenterVertically) {
                title()
                if (status != null) StatusPill(status, style.supportingColor)
            }
            supporting()
        }
        Icon(AiIcons.ExpandMore, toggleLabel, Modifier.size(18.dp).rotate(rotation), style.supportingColor)
    }
}

/** What kind of tool: a skill, what the call does ([ToolPart.category]), a provider's (e.g. an MCP server's), or a plain function. */
internal val ToolPart.icon: ImageVector
    get() = when {
        kind is ToolKind.Skill -> AiIcons.MenuBook
        else -> category?.icon ?: if (source != null) AiIcons.Extension else AiIcons.Function
    }

internal val ToolCategory.icon: ImageVector
    get() = when (this) {
        ToolCategory.READ -> AiIcons.Description
        ToolCategory.EDIT -> AiIcons.Edit
        ToolCategory.DELETE -> AiIcons.Delete
        ToolCategory.MOVE -> AiIcons.DriveFileMove
        ToolCategory.SEARCH -> AiIcons.Search
        ToolCategory.EXECUTE -> AiIcons.Terminal
        ToolCategory.THINK -> AiIcons.Psychology
        ToolCategory.FETCH -> AiIcons.Language
        ToolCategory.SWITCH_MODE -> AiIcons.SwapHoriz
        ToolCategory.OTHER -> AiIcons.Function
    }

/**
 * The tool's name line: its title when it has one, else the raw name in code type, with a chip
 * for what it is — a Skill for skill loads, the provider (e.g. an MCP server) for [ToolPart.source].
 */
@Composable
private fun ToolTitle(part: ToolPart) {
    val kind = part.kind
    val (title, badge) = when {
        kind is ToolKind.Skill -> (kind.skill ?: part.displayName) to stringResource(R.string.ai_skill)
        else -> part.displayName to part.source
    }
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(
            title,
            style = if (part.title == null && kind is ToolKind.Function) MaterialTheme.typography.labelLarge.copy(fontFamily = LocalCodeFontFamily.current, fontSize = 13.sp) else MaterialTheme.typography.labelLarge,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.widthIn(max = 180.dp),
        )
        badge?.let {
            Surface(color = MaterialTheme.colorScheme.secondaryContainer, shape = MaterialTheme.shapes.extraSmall) {
                Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSecondaryContainer, maxLines = 1, modifier = Modifier.padding(horizontal = 6.dp, vertical = 1.dp))
            }
        }
    }
}

/** Live progress while a long tool reports it, else the arguments. */
private fun subtitle(part: ToolPart): String {
    if (part.state == ToolState.INPUT_STREAMING) return "…"
    val value = if (part.preliminary) part.output.orEmpty() else part.input
    return shortToolText(value)
}

/** No raw objects in a collapsed row. Full input stays available in details and approvals. */
internal fun shortToolText(value: String): String {
    if (value.isBlank() || value.length > 4096) return ""
    val raw = value.trim()
    if (!raw.startsWith("{") && !raw.startsWith("[") && !raw.startsWith('"')) return raw.take(120)
    val json = raw.parseJsonOrNull()
    return (json as? kotlinx.serialization.json.JsonPrimitive)?.content?.take(120).orEmpty()
}


@OptIn(ExperimentalMaterial3ExpressiveApi::class)
@Composable
internal fun StatusPill(state: ToolState, neutral: Color = MaterialTheme.colorScheme.onSurfaceVariant) {
    val scheme = MaterialTheme.colorScheme
    // Quiet when all is well; colour only where the user should look (approval, error, denial).
    val (label, content) = when (state) {
        ToolState.INPUT_STREAMING, ToolState.INPUT_AVAILABLE -> stringResource(R.string.ai_tool_running) to neutral
        ToolState.OUTPUT_AVAILABLE -> stringResource(R.string.ai_tool_done) to neutral
        ToolState.APPROVAL_REQUESTED -> stringResource(R.string.ai_tool_approval) to scheme.tertiary
        ToolState.OUTPUT_ERROR -> stringResource(R.string.ai_tool_error) to scheme.error
        ToolState.OUTPUT_DENIED -> stringResource(R.string.ai_tool_denied) to scheme.error
    }
    androidx.compose.runtime.CompositionLocalProvider(androidx.compose.material3.LocalContentColor provides content) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            when (state) {
                ToolState.OUTPUT_AVAILABLE -> Icon(AiIcons.CheckCircle, null, Modifier.size(AiSize.badgeIcon))
                ToolState.OUTPUT_ERROR -> Icon(AiIcons.ErrorOutline, null, Modifier.size(AiSize.badgeIcon))
                ToolState.OUTPUT_DENIED -> Icon(AiIcons.Block, null, Modifier.size(AiSize.badgeIcon))
                ToolState.APPROVAL_REQUESTED -> Icon(AiIcons.PanTool, null, Modifier.size(AiSize.badgeIcon))
                else -> LoadingIndicator(Modifier.size(16.dp), color = content)
            }
            Text(label, style = MaterialTheme.typography.labelMedium, color = content)
        }
    }
}

/** Output written for a terminal (colors, progress redraws), shown as a terminal would. */
@Composable
private fun TerminalSection(title: String, output: String, labelColor: Color) {
    val scheme = MaterialTheme.colorScheme
    val dark = MaterialTheme.isDark
    val hidden = stringResource(R.string.ai_earlier_lines)
    val text = remember(output, dark) {
        AnsiText.parse(output, scheme.onSurface, scheme.surfaceContainerHighest, darkSurface = dark, scrollback = 1_000, hiddenNote = { n -> hidden.format(n) })
    }
    StyledSection(title, text, labelColor)
}

@Composable
private fun Section(title: String, body: String, labelColor: Color, color: Color = MaterialTheme.colorScheme.onSurface) =
    StyledSection(title, AnnotatedString(body), labelColor, color)

@Composable
private fun StyledSection(title: String, body: AnnotatedString, labelColor: Color, color: Color = MaterialTheme.colorScheme.onSurface) {
    Column {
        Text(title, style = MaterialTheme.typography.labelMedium, color = labelColor)
        Surface(
            color = MaterialTheme.colorScheme.surfaceContainerHighest,
            shape = MaterialTheme.shapes.medium,
            modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
        ) {
            SelectionContainer {
                Text(
                    text = body,
                    color = color,
                    style = MaterialTheme.typography.bodySmall.copy(fontFamily = LocalCodeFontFamily.current),
                    softWrap = false,
                    modifier = Modifier.fadingHorizontalScroll().padding(12.dp),
                )
            }
        }
    }
}

private val prettyJson = Json { prettyPrint = true }

private fun String.parseJsonOrNull(): JsonElement? =
    if (isBlank()) null else runCatching { Json.parseToJsonElement(this) }.getOrNull()

private fun String.prettyJson(): String =
    parseJsonOrNull()?.let { prettyJson.encodeToString(JsonElement.serializer(), it) } ?: this

internal fun String.compactJson(): String = parseJsonOrNull()?.toString() ?: this

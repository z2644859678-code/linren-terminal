package dev.ai.elements.ui.chat

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.ai.elements.core.chat.AgentTaskStatus
import dev.ai.elements.core.model.ToolState
import dev.ai.elements.ui.R
import dev.ai.elements.ui.icons.AiIcons
import dev.ai.elements.ui.theme.*

/** Display-only tool step. Supply a local label, never raw arguments or an approval handle. */
@Immutable
data class AgentTimelineStep(
    val id: String,
    val label: String,
    val state: ToolState,
    val preliminary: Boolean = false,
)

internal fun AgentTimelineStep.displayStatus(run: AgentTaskStatus): AgentTaskStatus {
    val pending = if (run.isActive) AgentTaskStatus.RUNNING else AgentTaskStatus.INTERRUPTED
    return when (state) {
        ToolState.INPUT_STREAMING, ToolState.INPUT_AVAILABLE -> pending
        ToolState.APPROVAL_REQUESTED -> if (run.isActive) AgentTaskStatus.WAITING_APPROVAL else pending
        ToolState.OUTPUT_AVAILABLE -> if (preliminary) pending else AgentTaskStatus.COMPLETED
        ToolState.OUTPUT_DENIED -> AgentTaskStatus.CANCELLED
        ToolState.OUTPUT_ERROR -> AgentTaskStatus.FAILED
    }
}

/**
 * Compact activity for one turn, from admission through the final receipt. The host owns the
 * localized [headline], step order and allowed navigation. [onInspect] opens read-only details
 * by call ID. Empty or duplicated IDs cannot dispatch. Only [action] supplies live controls.
 * Scope [runId] to a unique run in this conversation. Keep full history behind [onOpen].
 */
@Composable
fun AgentTimeline(
    runId: String,
    status: AgentTaskStatus,
    headline: String,
    onOpen: () -> Unit,
    modifier: Modifier = Modifier,
    steps: List<AgentTimelineStep> = emptyList(),
    context: String? = null,
    onInspect: ((String) -> Unit)? = null,
    action: (@Composable () -> Unit)? = null,
) {
    var expanded by rememberSaveable(runId) { mutableStateOf(false) }
    val theme = LocalAiElementStyle.current
    val style = theme[AiElementSlot.Timeline] ?: theme[if (status.isActive) AiElementSlot.Task else AiElementSlot.Report]
    val scheme = MaterialTheme.colorScheme
    val ink = style?.supportingColor ?: scheme.onSurfaceVariant
    val accent = when {
        status.needsAttention -> scheme.tertiary
        status == AgentTaskStatus.FAILED -> scheme.error
        else -> style?.accentColor ?: scheme.primary
    }
    val (titleRes, glyph) = timelineAppearance(status)
    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = style?.shape ?: MaterialTheme.shapes.medium,
        color = style?.containerColor ?: scheme.surfaceContainerLow,
        contentColor = style?.contentColor ?: scheme.onSurface,
        border = style?.border, shadowElevation = style?.shadowElevation ?: 0.dp,
    ) {
        BoxWithConstraints(Modifier.fillMaxWidth()) {
            val stack = action != null && (maxWidth < 300.dp || LocalDensity.current.fontScale > 1.3f)
            Column {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Row(Modifier.weight(1f).heightIn(min = AiSize.touchTarget)
                        .clickable(role = Role.Button, onClick = onOpen)
                        .semantics { if (status.isActive) liveRegion = LiveRegionMode.Polite }
                        .padding(horizontal = AiSpacing.m, vertical = AiSpacing.s),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(AiSpacing.s)) {
                        Icon(glyph, stringResource(titleRes), Modifier.size(18.dp), tint = accent)
                        Column {
                            if (!context.isNullOrBlank()) Text(context, style = MaterialTheme.typography.labelSmall,
                                color = ink, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(headline, style = MaterialTheme.typography.labelLarge, maxLines = 3, overflow = TextOverflow.Ellipsis)
                        }
                    }
                    if (!stack && action != null) Box(Modifier.widthIn(max = 120.dp)) { action() }
                    if (steps.isNotEmpty()) {
                        val hint = stringResource(if (expanded) R.string.ai_expanded else R.string.ai_collapsed)
                        IconButton(onClick = { expanded = !expanded }, modifier = Modifier
                            .testTag("timeline-toggle-$runId").semantics { stateDescription = hint }) {
                            Icon(AiIcons.ExpandMore, stringResource(if (expanded) R.string.ai_collapse else R.string.ai_expand),
                                Modifier.rotate(if (expanded) 180f else 0f), tint = ink)
                        }
                    }
                }
                if (stack) Box(Modifier.padding(start = AiSpacing.m)) { action() }
                if (expanded && steps.isNotEmpty()) {
                    val counts = steps.groupingBy { it.id }.eachCount()
                    HorizontalDivider(color = ink.copy(alpha = 0.2f))
                    if (steps.size > 6) TextButton(onClick = onOpen) { Text(stringResource(R.string.ai_task_details)) }
                    steps.takeLast(6).forEachIndexed { index, step ->
                        val clickable = onInspect != null && step.id.isNotBlank() && counts[step.id] == 1
                        val navigate = if (clickable) Modifier.clickable(role = Role.Button) { onInspect(step.id) } else Modifier
                        val state = step.displayStatus(status)
                        val color = when {
                            state == AgentTaskStatus.FAILED -> scheme.error
                            state.needsAttention -> scheme.tertiary
                            state.isActive -> accent
                            else -> ink
                        }
                        Row(Modifier.fillMaxWidth().then(navigate)
                            .testTag("timeline-step-$runId-${(steps.size - 6).coerceAtLeast(0) + index}")
                            .heightIn(min = AiSize.touchTarget).padding(horizontal = AiSpacing.m, vertical = AiSpacing.xs),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(AiSpacing.s)) {
                            Box(Modifier.width(3.dp).height(18.dp).background(color, MaterialTheme.shapes.small))
                            Text(step.label, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium,
                                maxLines = 2, overflow = TextOverflow.Ellipsis)
                            Text(stringResource(if (step.state == ToolState.OUTPUT_DENIED) R.string.ai_tool_denied
                                else timelineAppearance(state).first), color = color, style = MaterialTheme.typography.labelMedium)
                            if (clickable) Icon(AiIcons.ExpandMore, null, Modifier.size(16.dp).rotate(-90f), tint = ink)
                        }
                    }
                }
            }
        }
    }
}

internal fun timelineAppearance(status: AgentTaskStatus) = when (status) {
    AgentTaskStatus.QUEUED -> R.string.ai_task_queued to AiIcons.Schedule
    AgentTaskStatus.RUNNING -> R.string.ai_tool_running to AiIcons.PlayCircle
    AgentTaskStatus.WAITING_APPROVAL -> R.string.ai_task_needs_approval to AiIcons.PanTool
    AgentTaskStatus.WAITING_INPUT -> R.string.ai_task_needs_input to AiIcons.HelpOutline
    AgentTaskStatus.COMPLETED -> R.string.ai_step_done to AiIcons.CheckCircle
    AgentTaskStatus.FAILED -> R.string.ai_task_failed to AiIcons.ErrorOutline
    AgentTaskStatus.CANCELLED -> R.string.ai_task_cancelled to AiIcons.Cancel
    AgentTaskStatus.INTERRUPTED -> R.string.ai_task_interrupted to AiIcons.Pause
}

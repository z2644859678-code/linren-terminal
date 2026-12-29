package dev.ai.elements.ui.chat

import dev.ai.elements.ui.icons.AiIcons
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.ExperimentalMaterial3ExpressiveApi
import androidx.compose.material3.Icon
import androidx.compose.material3.LoadingIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.contentColorFor
import androidx.compose.runtime.Composable
import dev.ai.elements.ui.theme.AiType
import androidx.compose.foundation.layout.heightIn
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import dev.ai.elements.ui.R
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiSpacing
import dev.ai.elements.ui.theme.AiSurfaceStyle
import dev.ai.elements.ui.theme.LocalAiElementStyle
import dev.ai.elements.ui.theme.LocalCodeFontFamily

/** Progress of a plan / task / chain-of-thought step. */
enum class StepStatus { PENDING, ACTIVE, COMPLETE }

/** One step of a plan, task or chain of thought; [badges] are short tags such as files or URLs. */
data class WorkflowStep(
    val label: String,
    val description: String? = null,
    val status: StepStatus = StepStatus.PENDING,
    /** Small chips under the step: search results, files touched… */
    val badges: List<String> = emptyList(),
)

/**
 * A multi-step reasoning trace (AI Elements `<ChainOfThought>`): a vertical
 * timeline of steps with status, descriptions and result badges.
 */
@Composable
fun ChainOfThought(
    steps: List<WorkflowStep>,
    modifier: Modifier = Modifier,
    title: String = stringResource(R.string.ai_chain_of_thought),
    stateKey: String? = null,
) {
    Collapsible(title, AiIcons.Route, streaming = steps.any { it.status == StepStatus.ACTIVE }, modifier = modifier, stateKey = stateKey ?: title) {
        steps.forEachIndexed { index, step -> TimelineStep(step, isLast = index == steps.lastIndex) }
    }
}

/**
 * An agent's plan (AI Elements `<Plan>`): title, summary and the planned
 * steps; shimmers while it is still being written.
 */
@Composable
fun Plan(
    title: String,
    description: String,
    steps: List<WorkflowStep>,
    modifier: Modifier = Modifier,
    streaming: Boolean = false,
    /** 折叠状态的稳定 key（如卡片 id）；不传时退回标题 —— 进度标题会变，传 id 才能保持展开状态 */
    stateKey: String? = null,
) {
    val surface = LocalAiElementStyle.current[AiElementSlot.Plan]
    Collapsible(title, AiIcons.Checklist, streaming = streaming, subtitle = description, modifier = modifier, surface = surface, stateKey = stateKey ?: title) {
        steps.forEach { step ->
            Row(horizontalArrangement = Arrangement.spacedBy(AiSpacing.s), verticalAlignment = Alignment.Top) {
                StatusIcon(step.status, Modifier.padding(top = 2.dp), surface)
                Text(step.label, style = MaterialTheme.typography.bodyMedium)
            }
        }
    }
}

/**
 * A unit of agent work (AI Elements `<Task>`): a collapsible title with the
 * items done so far; file names render as monospace chips.
 */
@Composable
fun Task(title: String, items: List<WorkflowStep>, modifier: Modifier = Modifier, stateKey: String? = null) {
    val surface = LocalAiElementStyle.current[AiElementSlot.Task]
    Collapsible(title, AiIcons.Checklist, streaming = items.any { it.status == StepStatus.ACTIVE }, modifier = modifier, surface = surface, stateKey = stateKey ?: title) {
        items.forEach { item ->
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(item.label, style = MaterialTheme.typography.bodyMedium, color = surface?.supportingColor ?: MaterialTheme.colorScheme.onSurfaceVariant)
                Badges(item.badges)
            }
        }
    }
}

@Composable
private fun TimelineStep(step: WorkflowStep, isLast: Boolean) {
    val railColor = MaterialTheme.colorScheme.outlineVariant
    val rail = if (isLast) Modifier else Modifier.drawBehind {
        val x = if (layoutDirection == LayoutDirection.Ltr) 9.dp.toPx() else size.width - 9.dp.toPx()
        val start = 22.dp.toPx()
        val end = size.height - 4.dp.toPx()
        if (end > start) drawLine(railColor, Offset(x, start), Offset(x, end), strokeWidth = 2.dp.toPx())
    }
    Row(rail, horizontalArrangement = Arrangement.spacedBy(AiSpacing.m)) {
        StatusIcon(step.status)
        Column(Modifier.padding(bottom = if (isLast) 0.dp else 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(step.label, style = MaterialTheme.typography.titleSmall)
            step.description?.let {
                Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Badges(step.badges)
        }
    }
}

@Composable
private fun Badges(badges: List<String>) {
    if (badges.isEmpty()) return
    FlowRow(horizontalArrangement = Arrangement.spacedBy(AiSpacing.s), verticalArrangement = Arrangement.spacedBy(AiSpacing.s)) {
        badges.forEach { badge ->
            Surface(color = MaterialTheme.colorScheme.secondaryContainer, shape = MaterialTheme.shapes.small) {
                Text(
                    badge,
                    style = MaterialTheme.typography.labelSmall.copy(fontFamily = LocalCodeFontFamily.current),
                    modifier = Modifier.padding(horizontal = 8.dp, vertical = AiSpacing.xs),
                )
            }
        }
    }
}

@OptIn(ExperimentalMaterial3ExpressiveApi::class)
@Composable
private fun StatusIcon(status: StepStatus, modifier: Modifier = Modifier, surface: AiSurfaceStyle? = null) {
    val scheme = MaterialTheme.colorScheme
    when (status) {
        StepStatus.COMPLETE -> Icon(AiIcons.CheckCircle, stringResource(R.string.ai_step_done), modifier.size(18.dp), surface?.accentColor ?: scheme.primary)
        StepStatus.ACTIVE -> if (surface == null) LoadingIndicator(modifier.size(18.dp))
            else LoadingIndicator(modifier.size(18.dp), color = surface.accentColor)
        StepStatus.PENDING -> Icon(AiIcons.RadioButtonUnchecked, stringResource(R.string.ai_step_pending), modifier.size(18.dp), surface?.supportingColor ?: scheme.outline)
    }
}

/** Shared collapsible container for the workflow components. */
@OptIn(ExperimentalMaterial3ExpressiveApi::class)
@Composable
private fun Collapsible(
    title: String,
    icon: ImageVector,
    streaming: Boolean,
    modifier: Modifier = Modifier,
    subtitle: String? = null,
    surface: AiSurfaceStyle? = null,
    stateKey: String = title,
    initiallyOpen: Boolean = false,
    content: @Composable () -> Unit,
) {
    // 默认收起，点标题栏展开；用稳定的 stateKey 记住展开状态，进度标题变化时不重置
    var open by rememberSaveable(stateKey) { mutableStateOf(initiallyOpen) }
    val rotation by animateFloatAsState(if (open) 180f else 0f, MaterialTheme.motionScheme.fastSpatialSpec(), label = "chevron")
    val expansion = stringResource(if (open) R.string.ai_expanded else R.string.ai_collapsed)
    val background = surface?.containerColor ?: MaterialTheme.colorScheme.surfaceContainerLow
    Surface(
        onClick = { open = !open },
        color = background,
        contentColor = surface?.contentColor ?: contentColorFor(background),
        shape = surface?.shape ?: MaterialTheme.shapes.medium,
        border = surface?.border,
        shadowElevation = surface?.shadowElevation ?: 0.dp,
        modifier = modifier.fillMaxWidth().semantics { stateDescription = expansion },
    ) {
        // Same shape and rhythm as a tool call: one header line, then the items.
        Column(Modifier.padding(horizontal = 12.dp, vertical = 8.dp)) {
            if (surface != null) {
                StyledTraceHeader(
                    surface, icon, rotation,
                    toggleLabel = stringResource(if (open) R.string.ai_collapse else R.string.ai_expand),
                    title = {
                        if (streaming) ShimmerText(title, style = MaterialTheme.typography.titleSmall)
                        else Text(title, style = MaterialTheme.typography.titleSmall)
                    },
                ) {
                    if (!subtitle.isNullOrBlank()) {
                        Text(subtitle, style = AiType.small, color = surface.supportingColor)
                    }
                }
            } else {
                TraceHeader(AiSpacing.s, Modifier.heightIn(min = 24.dp)) {
                    Icon(icon, null, Modifier.size(16.dp), MaterialTheme.colorScheme.onSurfaceVariant)
                    ShimmerText(title, active = streaming, style = MaterialTheme.typography.labelLarge)
                    Text(
                        subtitle.orEmpty(),
                        style = AiType.small,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    Icon(
                        AiIcons.ExpandMore,
                        if (open) stringResource(R.string.ai_collapse) else stringResource(R.string.ai_expand),
                        Modifier.size(18.dp).rotate(rotation),
                        MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            AnimatedVisibility(
                visible = open,
                enter = expandVertically(MaterialTheme.motionScheme.defaultSpatialSpec()) + fadeIn(),
                exit = shrinkVertically(MaterialTheme.motionScheme.fastSpatialSpec()) + fadeOut(),
            ) {
                Column(
                    Modifier.padding(top = AiSpacing.s, bottom = 2.dp).fillMaxWidth(),
                    verticalArrangement = Arrangement.spacedBy(if (surface?.decorated == true) AiSpacing.m else 6.dp),
                ) {
                    content()
                }
            }
        }
    }
}

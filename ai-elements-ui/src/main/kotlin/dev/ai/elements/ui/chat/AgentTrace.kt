package dev.ai.elements.ui.chat

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.material3.Icon
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.contentColorFor
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.dp
import dev.ai.elements.core.chat.AgentTaskStatus
import dev.ai.elements.ui.R
import dev.ai.elements.ui.icons.AiIcons
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiSize
import dev.ai.elements.ui.theme.AiSpacing
import dev.ai.elements.ui.theme.LocalAiElementStyle

/**
 * A vertical record of work. Compose [TraceStep]s to mix plain status lines, expandable results
 * and actions that open an app-owned destination. For a dynamic list, wrap each step in a
 * Compose key using its stable ID so expansion follows the step when the list changes.
 */
@Composable
fun AgentTrace(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) {
    WorkSurface(AiElementSlot.Tool, modifier, content)
}

/**
 * One independently expandable step. A plain line has no toggle when [content] is absent.
 * [leading] replaces the status icon. The localized status remains visible. [action] is a
 * separate control, so inspecting a result never triggers the action or vice versa.
 */
@Composable
fun TraceStep(
    title: String,
    status: AgentTaskStatus,
    modifier: Modifier = Modifier,
    description: String? = null,
    initiallyExpanded: Boolean = false,
    leading: (@Composable () -> Unit)? = null,
    action: (@Composable () -> Unit)? = null,
    content: (@Composable () -> Unit)? = null,
) {
    var expanded by rememberSaveable { mutableStateOf(initiallyExpanded) }
    val state = stringResource(if (expanded) R.string.ai_expanded else R.string.ai_collapsed)
    val toggle = if (content == null) Modifier else Modifier
        .semantics { stateDescription = state }
        .clickable(role = Role.Button) { expanded = !expanded }
    BoxWithConstraints(modifier.fillMaxWidth()) {
        val stack = maxWidth < 320.dp || LocalDensity.current.fontScale > 1.3f
        Column {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                WorkLine(
                    title = title, status = status, slot = AiElementSlot.Tool,
                    description = description, leading = leading, modifier = Modifier.weight(1f).then(toggle),
                ) {
                    if (content != null) Icon(AiIcons.ExpandMore, null, Modifier.rotate(if (expanded) 180f else 0f))
                }
                if (action != null && !stack) Box(Modifier.widthIn(max = 112.dp).padding(end = AiSpacing.s)) { action() }
            }
            if (action != null && stack) {
                Box(Modifier.align(Alignment.End).padding(end = AiSpacing.m)) { action() }
            }
            if (expanded && content != null) {
                Box(Modifier.fillMaxWidth().padding(start = if (stack) AiSpacing.l else 48.dp, end = AiSpacing.l, bottom = AiSpacing.m)) {
                    content()
                }
            }
        }
    }
}

@Composable
internal fun WorkSurface(slot: AiElementSlot, modifier: Modifier, content: @Composable ColumnScope.() -> Unit) {
    val style = LocalAiElementStyle.current[slot]
    val background = style?.containerColor ?: MaterialTheme.colorScheme.surfaceContainerLow
    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = style?.shape ?: MaterialTheme.shapes.medium,
        color = background,
        contentColor = style?.contentColor ?: contentColorFor(background),
        border = style?.border,
        shadowElevation = style?.shadowElevation ?: 0.dp,
    ) {
        Column(Modifier.padding(vertical = AiSpacing.xs), content = content)
    }
}

/** Shared status vocabulary for task outcomes and individual trace steps. */
@Composable
internal fun WorkLine(
    title: String,
    status: AgentTaskStatus,
    slot: AiElementSlot,
    modifier: Modifier,
    description: String? = null,
    unread: Boolean = false,
    leading: (@Composable () -> Unit)? = null,
    trailing: @Composable () -> Unit,
) {
    val (label, icon) = timelineAppearance(status)
    val style = LocalAiElementStyle.current[slot]
    val colors = MaterialTheme.colorScheme
    val supporting = style?.supportingColor ?: colors.onSurfaceVariant
    val accent = when {
        status == AgentTaskStatus.FAILED -> colors.error
        status.needsAttention -> colors.tertiary
        status == AgentTaskStatus.RUNNING || unread -> style?.accentColor ?: colors.primary
        else -> supporting
    }
    Row(
        modifier.fillMaxWidth().heightIn(min = AiSize.touchTarget).padding(horizontal = AiSpacing.l, vertical = AiSpacing.s),
        horizontalArrangement = Arrangement.spacedBy(AiSpacing.m),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        val badge = if (style?.decorated == true) Modifier.background(accent.copy(alpha = .10f), style.shape).padding(6.dp) else Modifier
        CompositionLocalProvider(LocalContentColor provides accent) {
            Box(badge.size(20.dp), contentAlignment = Alignment.Center) {
                if (leading == null) Icon(icon, null) else leading()
            }
        }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(title, style = MaterialTheme.typography.bodyMedium)
            val outcome = stringResource(label)
            Text(
                if (unread) "$outcome · ${stringResource(R.string.ai_task_unread)}" else outcome,
                style = MaterialTheme.typography.labelMedium,
                color = accent,
            )
            if (!description.isNullOrBlank()) Text(description, style = MaterialTheme.typography.bodySmall, color = supporting)
        }
        CompositionLocalProvider(LocalContentColor provides supporting) { trailing() }
    }
}

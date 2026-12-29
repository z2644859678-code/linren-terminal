package dev.ai.elements.ui.chat

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.contentColorFor
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.ai.elements.core.chat.AgentTaskView
import dev.ai.elements.core.chat.AgentTaskStatus
import dev.ai.elements.core.chat.InputResponse
import dev.ai.elements.core.chat.ToolDecision
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role as MessageRole
import dev.ai.elements.core.model.SourcePart
import dev.ai.elements.core.model.ToolPart
import dev.ai.elements.core.model.ToolState
import dev.ai.elements.ui.R
import dev.ai.elements.ui.icons.AiIcons
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiSize
import dev.ai.elements.ui.theme.AiSpacing
import dev.ai.elements.ui.theme.AiSurfaceStyle
import dev.ai.elements.ui.theme.LocalAiElementStyle

/** Compact entry point to [AgentTaskList]. Pass the tasks for the desired conversation or the whole app. */
@Composable
fun AgentTaskBar(tasks: List<AgentTaskView>, onOpen: () -> Unit, modifier: Modifier = Modifier) {
    val active = tasks.count(TaskFilter.ACTIVE::includes)
    val inbox = tasks.count(TaskFilter.INBOX::includes)
    val style = LocalAiElementStyle.current[AiElementSlot.Task]
    val background = style?.containerColor ?: MaterialTheme.colorScheme.surfaceContainer
    Surface(
        onClick = onOpen,
        modifier = modifier.fillMaxWidth().semantics { role = Role.Button }.testTag("agent-task-bar"),
        color = background,
        contentColor = style?.contentColor ?: contentColorFor(background),
        shape = style?.shape ?: MaterialTheme.shapes.medium,
        border = style?.border,
        shadowElevation = style?.shadowElevation ?: 0.dp,
    ) {
        if (style == null) {
            TaskBarContent(active, inbox, null, compact = false)
        } else {
            BoxWithConstraints {
                // When the composer shares this row, reserve space for counts before decoration.
                TaskBarContent(active, inbox, style, compact = maxWidth < 174.dp * LocalDensity.current.fontScale)
            }
        }
    }
}

@Composable
private fun TaskBarContent(active: Int, inbox: Int, style: AiSurfaceStyle?, compact: Boolean) {
    Row(
        Modifier.heightIn(min = AiSize.touchTarget).padding(horizontal = AiSpacing.m, vertical = AiSpacing.xs),
        horizontalArrangement = Arrangement.spacedBy(AiSpacing.s),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        val accent = style?.accentColor ?: LocalContentColor.current
        if (!compact) Icon(AiIcons.Checklist, null, Modifier.taskGlyph(style, accent).size(20.dp), tint = accent)
        Column(Modifier.weight(1f)) {
            Text(
                if (active == 0) stringResource(R.string.ai_tasks) else stringResource(R.string.ai_tasks_active_count, active),
                style = MaterialTheme.typography.labelLarge,
            )
            if (inbox > 0) {
                Text(
                    stringResource(R.string.ai_tasks_inbox_count, inbox),
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    color = style?.accentColor ?: MaterialTheme.colorScheme.primary,
                    style = MaterialTheme.typography.labelMedium,
                )
            }
        }
        if (!compact) Icon(AiIcons.ChevronRight, null, Modifier.size(18.dp), tint = style?.supportingColor ?: LocalContentColor.current)
    }
}

/** Opens a particular task. Its goal and status remain visible when an answer is long. */
@Composable
fun AgentTaskCard(task: AgentTaskView, onOpen: () -> Unit, modifier: Modifier = Modifier) {
    TaskSummary(task, onOpen, modifier, report = false)
}

/**
 * A short result in the parent conversation. Active runs render nothing. The host can acknowledge
 * the result once the user opens it, using the same task and run IDs as the inbox.
 */
@Composable
fun AgentReport(task: AgentTaskView, onOpen: () -> Unit, modifier: Modifier = Modifier) {
    if (!task.isActive) TaskSummary(task, onOpen, modifier, report = true)
}

@Composable
private fun TaskSummary(task: AgentTaskView, onOpen: () -> Unit, modifier: Modifier, report: Boolean) {
    val style = LocalAiElementStyle.current[if (report) AiElementSlot.Report else AiElementSlot.Task]
    val decorated = style?.decorated == true
    val colors = MaterialTheme.colorScheme
    val background = style?.containerColor ?: if (report) colors.surfaceContainer else colors.surfaceContainerLow
    Surface(
        onClick = onOpen,
        modifier = modifier.fillMaxWidth().semantics { role = Role.Button }.testTag("agent-task-${task.id}"),
        shape = style?.shape ?: MaterialTheme.shapes.medium,
        color = background,
        contentColor = style?.contentColor ?: contentColorFor(background),
        border = style?.border,
        shadowElevation = style?.shadowElevation ?: 0.dp,
    ) {
        Column(
            Modifier.padding(if (decorated) AiSpacing.l else AiSpacing.m),
            verticalArrangement = Arrangement.spacedBy(if (decorated) AiSpacing.s else AiSpacing.xs),
        ) {
            TaskStatusLine(task, style)
            Text(
                task.goal,
                style = if (decorated) MaterialTheme.typography.titleMedium else MaterialTheme.typography.titleSmall,
                maxLines = 2, overflow = TextOverflow.Ellipsis,
            )
            val reply = task.messages.lastOrNull { it.role == MessageRole.ASSISTANT }
            val preview = when (task.status) {
                AgentTaskStatus.COMPLETED -> reply?.text
                AgentTaskStatus.WAITING_INPUT -> task.input?.message
                else -> task.error
            }
            if (!preview.isNullOrBlank()) {
                Text(
                    preview, style = MaterialTheme.typography.bodyMedium,
                    color = style?.supportingColor ?: colors.onSurfaceVariant,
                    maxLines = if (report) 4 else 2, overflow = TextOverflow.Ellipsis,
                )
            }
            if (report) {
                if (task.status == AgentTaskStatus.COMPLETED) {
                    InlineCitation(reply?.parts.orEmpty().filterIsInstance<SourcePart>().distinctBy { it.url }.take(6))
                }
                Text(
                    stringResource(R.string.ai_task_details),
                    style = MaterialTheme.typography.labelLarge, color = style?.accentColor ?: colors.primary,
                )
            }
        }
    }
}

internal enum class TaskFilter(val label: Int, val empty: Int) {
    ALL(R.string.ai_tasks_all, R.string.ai_tasks_empty),
    ACTIVE(R.string.ai_tasks_active, R.string.ai_tasks_none_active),
    INBOX(R.string.ai_tasks_inbox, R.string.ai_tasks_inbox_empty);

    fun includes(task: AgentTaskView): Boolean = when (this) {
        ALL -> true
        ACTIVE -> task.isActive
        INBOX -> task.unread || task.needsAttention
    }
}

/**
 * A task center in a bounded viewport. The host owns ordering and marks results read.
 * The inbox includes pending questions and approvals even after the task has been opened.
 */
@Composable
fun AgentTaskList(tasks: List<AgentTaskView>, onOpen: (AgentTaskView) -> Unit, modifier: Modifier = Modifier) {
    var filter by rememberSaveable { mutableStateOf(TaskFilter.ALL) }
    Column(modifier.fillMaxSize().testTag("agent-task-list")) {
        FlowRow(Modifier.padding(horizontal = AiSpacing.l), horizontalArrangement = Arrangement.spacedBy(AiSpacing.s)) {
            TaskFilter.entries.forEach { option ->
                FilterChip(
                    selected = filter == option,
                    onClick = { filter = option },
                    label = { Text(stringResource(option.label)) },
                    modifier = Modifier.testTag("agent-filter-${option.name.lowercase()}"),
                )
            }
        }
        key(filter) {
            TaskRows(tasks, filter, onOpen, Modifier.weight(1f))
        }
    }
}

/** Standalone inbox of unresolved requests and unread results. Opening an item is host-owned. */
@Composable
fun AgentInbox(tasks: List<AgentTaskView>, onOpen: (AgentTaskView) -> Unit, modifier: Modifier = Modifier) {
    TaskRows(tasks, TaskFilter.INBOX, onOpen, modifier.testTag("agent-inbox"))
}

@Composable
private fun TaskRows(tasks: List<AgentTaskView>, filter: TaskFilter, onOpen: (AgentTaskView) -> Unit, modifier: Modifier) {
    val visible = tasks.filter(filter::includes)
    val styled = LocalAiElementStyle.current[AiElementSlot.Task]?.decorated == true
    LazyColumn(
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(AiSpacing.l),
        verticalArrangement = Arrangement.spacedBy(if (styled) AiSpacing.m else AiSpacing.s),
    ) {
        if (visible.isEmpty()) {
            item { Text(stringResource(filter.empty), color = MaterialTheme.colorScheme.onSurfaceVariant) }
        }
        items(visible, key = { it.id }) { task -> AgentTaskCard(task, onOpen = { onOpen(task) }) }
    }
}

/** A tinted backing for the status glyph, including on custom shapes. */
private fun Modifier.taskGlyph(style: AiSurfaceStyle?, tint: Color): Modifier =
    if (style?.decorated == true) background(tint.copy(alpha = 0.10f), style.shape).padding(6.dp) else this

@Composable
internal fun TaskStatusLine(task: AgentTaskView, style: AiSurfaceStyle?) {
    val (label, icon) = when (task.status) {
        AgentTaskStatus.QUEUED -> R.string.ai_task_queued to AiIcons.Schedule
        AgentTaskStatus.RUNNING -> R.string.ai_tool_running to AiIcons.PlayCircle
        AgentTaskStatus.WAITING_APPROVAL -> R.string.ai_task_needs_approval to AiIcons.PanTool
        AgentTaskStatus.WAITING_INPUT -> R.string.ai_task_needs_input to AiIcons.HelpOutline
        AgentTaskStatus.COMPLETED -> R.string.ai_step_done to AiIcons.CheckCircle
        AgentTaskStatus.CANCELLED -> R.string.ai_task_cancelled to AiIcons.Cancel
        AgentTaskStatus.FAILED -> R.string.ai_task_failed to AiIcons.ErrorOutline
        AgentTaskStatus.INTERRUPTED -> R.string.ai_task_interrupted to AiIcons.Pause
    }
    val color = when {
        task.status == AgentTaskStatus.FAILED -> MaterialTheme.colorScheme.error
        task.needsAttention -> MaterialTheme.colorScheme.tertiary
        task.status == AgentTaskStatus.RUNNING && style != null -> style.accentColor
        else -> style?.supportingColor ?: MaterialTheme.colorScheme.onSurfaceVariant
    }
    val decorated = style?.decorated == true
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(AiSpacing.s)) {
        Icon(icon, null, Modifier.taskGlyph(style, color).size(if (decorated) 18.dp else AiSize.badgeIcon), tint = color)
        if (style == null) {
            Text(stringResource(label), modifier = Modifier.weight(1f), style = MaterialTheme.typography.labelMedium, color = color)
            if (task.unread) {
                Text(stringResource(R.string.ai_task_unread), color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.labelMedium)
            }
        } else {
            FlowRow(
                modifier = Modifier.weight(1f),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalArrangement = Arrangement.spacedBy(AiSpacing.xs),
                itemVerticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    stringResource(label), modifier = Modifier.padding(end = AiSpacing.s),
                    style = if (decorated) MaterialTheme.typography.labelLarge else MaterialTheme.typography.labelMedium,
                    color = color,
                )
                if (task.unread) {
                    val badge = if (decorated) {
                        Modifier.background(style.accentColor.copy(alpha = 0.09f), style.shape)
                            .padding(horizontal = AiSpacing.s, vertical = AiSpacing.xs)
                    } else Modifier
                    Text(
                        stringResource(R.string.ai_task_unread), modifier = badge, color = style.accentColor,
                        style = MaterialTheme.typography.labelMedium,
                    )
                }
            }
        }
    }
}

/**
 * One task's transcript, pending requests and follow-ups. Bind both callbacks to the displayed
 * task and run IDs. A new run resets the form state even when the backend reuses request IDs.
 * The host decides how to cancel or enqueue another turn.
 *
 * When rendering interactive custom parts (such as A2UI or MCP Apps) inside a task panel, wrap
 * this composable in a task-scoped `CompositionLocalProvider(LocalAiElementsRenderers provides ...)`
 * bound to `(task.id, task.runId)` so card actions never leak into the main conversation's
 * renderers or bypass [AgentAttentionCard].
 */
@Composable
fun AgentTaskDetail(
    task: AgentTaskView,
    onToolDecision: (String, ToolDecision) -> Unit,
    onInputResponse: (String, InputResponse) -> Unit,
    modifier: Modifier = Modifier,
) {
    key(task.id, task.runId) {
        val list = rememberLazyListState()
        val stick = rememberStickToBottomState(list)
        val pending = task.pendingTool()
        val style = LocalAiElementStyle.current[AiElementSlot.Task]
        val background = style?.containerColor ?: MaterialTheme.colorScheme.surfaceContainerLow
        Column(modifier.fillMaxSize().testTag("agent-task-detail")) {
            Surface(
                color = background,
                contentColor = style?.contentColor ?: contentColorFor(background),
                shape = style?.shape ?: RectangleShape,
                border = style?.border,
                shadowElevation = style?.shadowElevation ?: 0.dp,
                modifier = Modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite },
            ) {
                Column(Modifier.padding(AiSpacing.m)) { TaskStatusLine(task, style) }
            }
            LazyColumn(
                state = list,
                modifier = Modifier.weight(1f).fillMaxWidth().nestedScroll(stick.connection),
                contentPadding = PaddingValues(AiSpacing.l),
                verticalArrangement = Arrangement.spacedBy(AiSpacing.m),
            ) {
                if (task.messages.isEmpty()) item { Text(task.goal, style = MaterialTheme.typography.titleSmall) }
                items(task.messages, key = { it.id }) { message ->
                    // The pending action lives at the bottom, above the host's follow-up composer.
                    if (pending != null && message === task.messages.last() && message.parts.any { it === pending }) {
                        val rest = message.parts.filterNot { it === pending }
                        if (rest.isNotEmpty()) MessageItem(message.copy(parts = rest))
                    } else {
                        MessageItem(message)
                    }
                }
                task.error?.let { error -> item { Text(error, color = MaterialTheme.colorScheme.error) } }
                if (task.followUps.isNotEmpty()) {
                    item { Text(stringResource(R.string.ai_queued, task.followUps.size), style = MaterialTheme.typography.labelLarge) }
                    items(task.followUps) { Text(it, style = MaterialTheme.typography.bodyMedium) }
                }
                if (task.needsAttention) {
                    item { AgentAttentionCard(task, onToolDecision, onInputResponse) }
                }
            }
        }
    }
}

/**
 * Renders the one live request for this run. Bind callbacks to the same task and run IDs as the
 * displayed snapshot. Missing or ambiguous tool details allow denial only.
 */
@Composable
fun AgentAttentionCard(
    task: AgentTaskView,
    onToolDecision: (String, ToolDecision) -> Unit,
    onInputResponse: (String, InputResponse) -> Unit,
    modifier: Modifier = Modifier,
) {
    if (!task.needsAttention) return
    key(task.id, task.runId, task.approvalId, task.input?.id) {
        val target = modifier.testTag("agent-attention-${task.id}")
        if (task.status == AgentTaskStatus.WAITING_INPUT) {
            task.input?.let { request ->
                InputRequestCard(request, onRespond = { onInputResponse(request.id, it) }, modifier = target)
            }
        } else if (task.approvalId != null) {
            val id = requireNotNull(task.approvalId)
            val tool = task.pendingTool()
            if (tool != null) {
                // One decision cannot grant permission for future calls.
                ToolCall(tool, target, onApproval = { onToolDecision(id, ToolDecision(it)) }, onDecision = null)
            } else {
                Column(target) {
                    Text(stringResource(R.string.ai_task_missing_tool))
                    TextButton(onClick = { onToolDecision(id, ToolDecision(false)) }) {
                        Text(stringResource(R.string.ai_deny))
                    }
                }
            }
        }
    }
}

private fun AgentTaskView.pendingTool(): ToolPart? {
    if (status != AgentTaskStatus.WAITING_APPROVAL || approvalId == null) return null
    val reply = messages.lastOrNull()?.takeIf { it.role == MessageRole.ASSISTANT } ?: return null
    return reply.approvals().singleOrNull { it.id == approvalId }
}

private fun Message.approvals(): Sequence<ToolPart> = sequence {
    for (part in parts) {
        if (part !is ToolPart) continue
        if (part.state == ToolState.APPROVAL_REQUESTED) yield(part)
        part.subagent?.let { yieldAll(it.approvals()) }
    }
}

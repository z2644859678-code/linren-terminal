package dev.ai.elements.ui.chat

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import dev.ai.elements.core.chat.AgentTaskView
import dev.ai.elements.ui.R
import dev.ai.elements.ui.icons.AiIcons
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiSize
import dev.ai.elements.ui.theme.AiSpacing

/**
 * An inline overview of assigned work. Each collapsible group preserves the caller's order.
 * Open work includes questions and approvals. Finished work retains its exact outcome, including
 * failed, cancelled and interrupted runs. Use [Queue] for unsent prompts and [AgentTaskList]
 * for a full, scrollable task center.
 *
 * [sourceLabel] can identify a chat or project. [onOpen] receives the complete displayed
 * projection, including its conversation, task and run IDs. The host decides what to open.
 */
@Composable
fun AgentWorkQueue(
    tasks: List<AgentTaskView>,
    onOpen: (AgentTaskView) -> Unit,
    modifier: Modifier = Modifier,
    sourceLabel: (AgentTaskView) -> String? = { null },
) {
    val (open, finished) = tasks.partition { it.isActive }
    WorkSurface(AiElementSlot.Task, modifier) {
        if (tasks.isEmpty()) {
            Text(stringResource(R.string.ai_tasks_empty), Modifier.padding(AiSpacing.l), style = MaterialTheme.typography.bodyMedium)
        }
        if (open.isNotEmpty()) WorkGroup(open, true, onOpen, sourceLabel)
        if (open.isNotEmpty() && finished.isNotEmpty()) {
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = .55f))
        }
        if (finished.isNotEmpty()) WorkGroup(finished, false, onOpen, sourceLabel)
    }
}

@Composable
private fun WorkGroup(
    tasks: List<AgentTaskView>,
    active: Boolean,
    onOpen: (AgentTaskView) -> Unit,
    sourceLabel: (AgentTaskView) -> String?,
) {
    var expanded by rememberSaveable { mutableStateOf(true) }
    val state = stringResource(if (expanded) R.string.ai_expanded else R.string.ai_collapsed)
    val title = stringResource(if (active) R.string.ai_work_open else R.string.ai_work_finished, tasks.size)
    Row(
        Modifier.fillMaxWidth()
            .testTag(if (active) "work-open" else "work-finished")
            .semantics { stateDescription = state }
            .clickable(role = Role.Button) { expanded = !expanded }
            .heightIn(min = AiSize.touchTarget)
            .padding(horizontal = AiSpacing.l, vertical = AiSpacing.s),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(title, Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
        Icon(AiIcons.ExpandMore, null, Modifier.rotate(if (expanded) 180f else 0f))
    }
    if (expanded) {
        for (task in tasks) key(task.conversationId, task.id, task.runId) {
            WorkLine(
                title = task.goal,
                status = task.status,
                slot = AiElementSlot.Task,
                description = sourceLabel(task),
                unread = task.unread,
                modifier = Modifier.testTag("work-item-${task.id}").clickable(role = Role.Button) { onOpen(task) },
            ) { Icon(AiIcons.ChevronRight, null) }
        }
    }
}

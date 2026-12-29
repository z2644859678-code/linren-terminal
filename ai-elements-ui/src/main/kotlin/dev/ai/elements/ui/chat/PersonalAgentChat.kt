package dev.ai.elements.ui.chat

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.ai.elements.core.chat.AgentTaskView
import dev.ai.elements.core.chat.ChatController
import dev.ai.elements.ui.R
import dev.ai.elements.ui.theme.AiSpacing
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

/**
 * Compose chat with an explicit background action. Supply [tasks] for the visible conversation
 * in creation order. The caller owns task execution, navigation and read receipts. Use a separate
 * controller or Compose key for each conversation.
 *
 * [onDelegate] submits a prompt to the host and returns true once accepted. The host keeps the
 * work alive beyond the composition. The standard Send and Stop buttons operate on [controller].
 */
@Composable
fun PersonalAgentChat(
    controller: ChatController,
    tasks: List<AgentTaskView>,
    onDelegate: suspend (String) -> Boolean,
    onOpenTasks: () -> Unit,
    onOpenTask: (AgentTaskView) -> Unit,
    modifier: Modifier = Modifier,
) {
    key(controller) {
        val state by controller.state.collectAsStateWithLifecycle()
        val scope = rememberCoroutineScope()
        var input by rememberSaveable { mutableStateOf("") }
        var editRevision by remember { mutableIntStateOf(0) }
        var submitting by remember { mutableStateOf<String?>(null) }
        var failed by remember { mutableStateOf(false) }

        fun edit(text: String) {
            input = text
            editRevision++
            failed = false
        }

        fun delegate() {
            if (submitting != null || input.isBlank()) return
            val prompt = input.trim()
            val revision = editRevision
            submitting = prompt
            scope.launch {
                val accepted = try {
                    onDelegate(prompt)
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                    false
                } finally {
                    submitting = null
                }
                if (accepted && revision == editRevision) edit("")
                failed = !accepted
            }
        }

        BoxWithConstraints(modifier.fillMaxSize().imePadding()) {
            val showReport = maxHeight >= 400.dp
            Column(Modifier.fillMaxSize()) {
                Conversation(
                    state = state,
                    modifier = Modifier.weight(1f),
                    onRegenerate = controller::regenerate,
                    onDismissError = controller::dismissError,
                    onToolDecision = controller::respondToApproval,
                    onInputResponse = controller::respondToInput,
                    onSelectVersion = controller::selectVersion,
                    onRestoreCheckpoint = controller::restoreCheckpoint,
                )
                Queue(
                    items = state.queue,
                    paused = state.queuePaused,
                    onRemove = { controller.removeQueued(it.id) },
                    onSendNow = { controller.sendQueuedNow(it.id) },
                    modifier = Modifier.padding(horizontal = AiSpacing.s),
                )
                if (showReport) {
                    val pending = tasks.lastOrNull { it.needsAttention }
                    val inset = Modifier.padding(horizontal = AiSpacing.s)
                    if (pending != null) {
                        AgentTaskCard(pending, { onOpenTask(pending) }, inset)
                    } else {
                        tasks.lastOrNull { it.unread && !it.isActive }?.let { task ->
                            AgentReport(task, { onOpenTask(task) }, inset)
                        }
                    }
                }
                if (failed) {
                    Text(
                        stringResource(R.string.ai_task_submit_failed),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.padding(horizontal = AiSpacing.m).semantics { liveRegion = LiveRegionMode.Polite },
                    )
                }
                Row(
                    Modifier.fillMaxWidth().padding(start = AiSpacing.s, end = AiSpacing.s, top = AiSpacing.s),
                    horizontalArrangement = Arrangement.spacedBy(AiSpacing.s),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    AgentTaskBar(tasks, onOpenTasks, Modifier.weight(1f))
                    FilledTonalButton(
                        onClick = ::delegate,
                        enabled = submitting == null && input.isNotBlank(),
                        modifier = Modifier.testTag("delegate-task"),
                    ) { Text(stringResource(R.string.ai_task_delegate)) }
                }
                CompositionLocalProvider(LocalPromptSubmissionEnabled provides (input.trim() != submitting)) {
                    PromptInput(
                        value = input,
                        onValueChange = ::edit,
                        onSubmit = { if (input.trim() != submitting && controller.send(input)) edit("") },
                        onStop = controller::stop,
                        busy = state.isBusy,
                        allowQueue = true,
                        modifier = Modifier.padding(AiSpacing.s),
                    )
                }
            }
        }
    }
}

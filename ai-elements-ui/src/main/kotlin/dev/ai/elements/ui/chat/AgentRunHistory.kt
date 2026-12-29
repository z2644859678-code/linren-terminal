package dev.ai.elements.ui.chat

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.runtime.produceState
import androidx.compose.ui.text.AnnotatedString
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.withContext
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import dev.ai.elements.core.chat.AgentTaskView
import dev.ai.elements.core.model.FilePart
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Part
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.SourcePart
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.model.ToolPart
import dev.ai.elements.core.model.ToolState
import dev.ai.elements.ui.R
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiSpacing
import dev.ai.elements.ui.theme.LocalAiElementStyle

/**
 * Read-only, local inspection of one terminal run. Supply a view with a single assistant
 * message. The host owns access checks and redaction. [header] can show usage or timing.
 * No approvals, application renderers, remote file loads or model calls are involved.
 */
@Composable
fun AgentRunHistory(
    run: AgentTaskView,
    modifier: Modifier = Modifier,
    header: (@Composable () -> Unit)? = null,
) {
    RunContent(run, modifier, header, allowProgress = false)
}

/**
 * Observe a single run without granting control of it. Supply an empty message list while
 * queued or waiting for an attributable reply, then the current assistant message only.
 * A terminal run uses the same presentation as [AgentRunHistory]. The host owns access,
 * redaction and any separate navigation to the live approval surface.
 */
@Composable
fun AgentRunProgress(
    run: AgentTaskView,
    modifier: Modifier = Modifier,
    header: (@Composable () -> Unit)? = null,
) {
    RunContent(run, modifier, header, allowProgress = true)
}

/**
 * Read-only inspection scoped to a single call in a run. A missing or ambiguous ID never
 * selects a substitute. The host supplies the same authorized snapshot as [AgentRunProgress].
 */
@Composable
fun AgentToolInspection(
    run: AgentTaskView,
    toolCallId: String,
    modifier: Modifier = Modifier,
) {
    key(run.conversationId, run.id, run.runId, toolCallId) {
        val reply = run.messages.singleOrNull()?.takeIf { it.role == Role.ASSISTANT }
        val rows = remember(reply) { buildList { if (reply != null) addParts(reply, 0) } }
        val tool = rows.mapNotNull { it.part as? ToolPart }.singleOrNull {
            toolCallId.isNotBlank() && it.id == toolCallId
        }
        if (tool == null) {
            Text(stringResource(R.string.ai_run_unavailable), modifier.padding(AiSpacing.l))
        } else {
            LazyColumn(modifier.fillMaxSize().testTag("agent-tool-inspection"), contentPadding = PaddingValues(AiSpacing.l),
                verticalArrangement = Arrangement.spacedBy(AiSpacing.m)) {
                item { Text(run.goal, style = MaterialTheme.typography.titleMedium) }
                item { InspectTool(settledTool(tool, run.isActive), Modifier.fillMaxWidth(), focused = true) }
            }
        }
    }
}

@Composable
private fun settledTool(part: ToolPart, live: Boolean): ToolPart =
    if (!live && (part.isStreaming || part.preliminary)) part.copy(
        state = ToolState.OUTPUT_ERROR, preliminary = false,
        errorText = stringResource(R.string.ai_task_interrupted),
    ) else part

@Composable
private fun RunContent(
    run: AgentTaskView,
    modifier: Modifier,
    header: (@Composable () -> Unit)?,
    allowProgress: Boolean,
) {
    val live = allowProgress && run.isActive
    val reply = run.messages.singleOrNull()?.takeIf { it.role == Role.ASSISTANT }
    if ((!allowProgress && run.isActive) || (reply == null && !(live && run.messages.isEmpty()))) {
        Text(stringResource(R.string.ai_run_unavailable), modifier.padding(AiSpacing.l))
        return
    }
    key(run.conversationId, run.id, run.runId) {
        val rows = remember(reply) { buildList { if (reply != null) addParts(reply, 0) } }
        val list = rememberLazyListState()
        val follow = if (live) Modifier.nestedScroll(rememberStickToBottomState(list).connection) else Modifier
        LazyColumn(
            state = list,
            modifier = modifier.fillMaxSize().then(follow).testTag(if (live) "agent-run-progress" else "agent-run-history"),
            contentPadding = PaddingValues(AiSpacing.l),
            verticalArrangement = Arrangement.spacedBy(AiSpacing.m),
        ) {
            item {
                Text(run.goal, style = MaterialTheme.typography.titleMedium)
                if (live) TaskStatusLine(run, LocalAiElementStyle.current[AiElementSlot.Task])
            }
            if (header != null) item { header() }
            itemsIndexed(rows) { index, row ->
                val inset = Modifier.fillMaxWidth().padding(start = (row.depth.coerceAtMost(3) * 12).dp)
                when (val part = row.part) {
                    is ToolPart -> {
                        // A saved approval cannot be answered. Do not inherit a live decision
                        // callback from the surrounding conversation, even for a nested call.
                        InspectTool(settledTool(part, live), inset)
                    }
                    is TextPart -> {
                        if (live) Text(part.text, inset, style = MaterialTheme.typography.bodyLarge)
                        else key(part.id, part.text) {
                            val formatted = produceState(AnnotatedString(part.text)) {
                                value = withContext(Dispatchers.Default) {
                                    try {
                                        historyText(part.text) { ensureActive() }
                                    } catch (cancelled: CancellationException) {
                                        throw cancelled
                                    } catch (_: Exception) {
                                        AnnotatedString(part.text)
                                    }
                                }
                            }
                            Text(formatted.value, inset, style = MaterialTheme.typography.bodyLarge)
                        }
                    }
                    is FilePart -> {
                        Text(part.filename ?: part.mediaType, inset.testTag("run-file-$index"),
                            style = MaterialTheme.typography.labelLarge)
                    }
                    is SourcePart -> Text(part.title, inset, color = MaterialTheme.colorScheme.primary,
                        style = MaterialTheme.typography.labelLarge)
                    else -> Unit
                }
            }
        }
    }
}

private class RunRow(val part: Part, val depth: Int)

private fun MutableList<RunRow>.addParts(message: Message, depth: Int) {
    for (part in message.parts) {
        when (part) {
            is ToolPart -> {
                add(RunRow(part, depth))
                part.subagent?.let { addParts(it, depth + 1) }
            }
            is FilePart, is SourcePart -> add(RunRow(part, depth))
            is TextPart -> if (depth == 0 && part.text.isNotBlank()) add(RunRow(part, depth))
            else -> Unit // Never render reasoning, app-defined data, forms or interactive views.
        }
    }
}

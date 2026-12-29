package dev.ai.elements.core.chat

import dev.ai.elements.core.model.DataPart
import dev.ai.elements.core.model.FilePart
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Part
import dev.ai.elements.core.model.ReasoningPart
import dev.ai.elements.core.model.SourceDetails
import dev.ai.elements.core.model.SourcePart
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.model.ToolKind
import dev.ai.elements.core.model.ToolPart
import dev.ai.elements.core.model.ToolState
import dev.ai.elements.core.model.Usage
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull

/**
 * Folds one [ChatEvent] into the assistant [Message]. Pure, so it is trivially
 * unit-testable and every backend shares the exact same message semantics.
 *
 * Parts are keyed by id: a delta for an unknown id appends a new part at the
 * end, which preserves the interleaving order of multi-step agent runs.
 */
fun Message.reduce(event: ChatEvent, now: Long): Message = when (event) {
    is ChatEvent.TextDelta -> upsert<TextPart>(event.id, { TextPart(event.id, event.delta, isStreaming = true) }) {
        it.copy(text = it.text + event.delta, isStreaming = true)
    }

    is ChatEvent.TextEnd -> updateExisting<TextPart>(event.id) { it.copy(isStreaming = false) }

    is ChatEvent.ReasoningDelta -> upsert<ReasoningPart>(
        event.id,
        { ReasoningPart(event.id, event.delta, isStreaming = true, startedAt = now) },
    ) { it.copy(text = it.text + event.delta, isStreaming = true) }

    is ChatEvent.ReasoningEnd -> updateExisting<ReasoningPart>(event.id) { it.finish(now) }

    is ChatEvent.ToolInputStart -> upsert<ToolPart>(event.id, { ToolPart(event.id, event.name, title = event.title) }) {
        it.copy(title = event.title ?: it.title)
    }

    is ChatEvent.ToolInputDelta -> updateExisting<ToolPart>(event.id) { it.copy(input = it.input + event.delta) }

    is ChatEvent.ToolInputAvailable -> upsert<ToolPart>(
        event.id,
        { ToolPart(event.id, event.name, ToolState.INPUT_AVAILABLE, event.input, title = event.title, kind = event.kind ?: ToolKind.Function, source = event.source, category = event.category, location = event.location) },
    ) {
        // A call that already has a (preliminary) result or awaits approval keeps its state.
        val state = if (it.state == ToolState.INPUT_STREAMING) ToolState.INPUT_AVAILABLE else it.state
        it.copy(name = event.name, state = state, input = event.input, title = event.title ?: it.title, kind = event.kind ?: it.kind, source = event.source ?: it.source, category = event.category ?: it.category, location = event.location ?: it.location)
    }

    is ChatEvent.ToolOutput -> updateExisting<ToolPart>(event.id) {
        if (it.state == ToolState.OUTPUT_DENIED) it
        else if (event.preliminary) it.copy(state = if (it.state == ToolState.INPUT_STREAMING) ToolState.INPUT_AVAILABLE else it.state, output = event.output, preliminary = true)
        else it.copy(state = ToolState.OUTPUT_AVAILABLE, output = event.output, preliminary = false)
    }

    is ChatEvent.SubagentUpdate -> updateExisting<ToolPart>(event.id) { it.copy(subagent = event.message) }

    is ChatEvent.Metadata -> {
        val key = SourceDetails.METADATA_KEY
        val previous = metadata?.get(key) as? JsonObject
        val incoming = event.metadata[key] as? JsonObject
        val merged = metadata.orEmpty() + event.metadata
        // Keep the first record for a URL, just as SourceUrl keeps the first title.
        copy(metadata = JsonObject(if (previous != null && incoming != null) {
            merged + (key to JsonObject(incoming + previous))
        } else merged))
    }

    is ChatEvent.ToolError -> updateExisting<ToolPart>(event.id) {
        it.copy(state = ToolState.OUTPUT_ERROR, errorText = event.error)
    }

    is ChatEvent.ToolApprovalRequest -> updateExisting<ToolPart>(event.id) { it.copy(state = ToolState.APPROVAL_REQUESTED, approvalAnswers = event.answers) }

    // Approved: back to running until the output arrives.
    is ChatEvent.ToolApproved -> updateExisting<ToolPart>(event.id) {
        if (it.state == ToolState.APPROVAL_REQUESTED) it.copy(state = ToolState.INPUT_AVAILABLE) else it
    }

    is ChatEvent.ToolDenied -> updateExisting<ToolPart>(event.id) { it.copy(state = ToolState.OUTPUT_DENIED, errorText = event.reason ?: it.errorText) }

    is ChatEvent.File -> upsert<FilePart>(event.id, { FilePart(event.id, event.mediaType, event.url) }) { it }

    is ChatEvent.Data -> upsert<DataPart>(event.id, { DataPart(event.id, event.name, event.data) }) {
        it.copy(name = event.name, data = event.data)
    }

    is ChatEvent.Usage -> copy(usage = (usage ?: Usage()) + Usage(event.inputTokens, event.outputTokens))

    is ChatEvent.SourceUrl ->
        if (parts.any { it is SourcePart && it.url == event.url }) this
        else copy(parts = parts + SourcePart(event.id, event.url, event.title))

    ChatEvent.Finish, is ChatEvent.Error -> this
}

/** Close every still-streaming part (end of turn, stop, or error). */
fun Message.finishStreaming(now: Long): Message = copy(
    parts = parts.map { part ->
        when (part) {
            is TextPart -> if (part.isStreaming) part.copy(isStreaming = false) else part
            is ReasoningPart -> if (part.isStreaming) part.finish(now) else part
            is ToolPart -> when {
                part.isStreaming -> part.copy(
                    state = ToolState.OUTPUT_ERROR,
                    errorText = part.errorText ?: "Interrupted",
                    subagent = part.subagent?.finishStreaming(now),
                )
                part.subagent?.isStreaming == true -> part.copy(subagent = part.subagent.finishStreaming(now))
                else -> part
            }
            is DataPart -> part.settledStreaming()
            is SourcePart, is FilePart -> part
        }
    },
)

private fun ReasoningPart.finish(now: Long) =
    copy(isStreaming = false, durationMs = durationMs ?: (now - startedAt).coerceAtLeast(0))

/**
 * `data-plan` 这类卡片把「进行中」写在 JSON 的 `streaming` / `steps[].status` 里，
 * 不走 [Part.isStreaming]。停止、报错或连接中断收尾时同步落下去，
 * 否则任务已经停了，卡片还会一直在转圈。
 */
private fun DataPart.settledStreaming(): DataPart {
    val obj = data as? JsonObject ?: return this
    var changed = false
    val settled = JsonObject(obj.mapValues { (key, value) ->
        when (key) {
            "streaming" -> {
                val flag = (value as? JsonPrimitive)?.booleanOrNull
                if (flag == true) {
                    changed = true
                    JsonPrimitive(false)
                } else {
                    value
                }
            }
            "steps" -> {
                val steps = value as? JsonArray ?: return@mapValues value
                JsonArray(steps.map { step ->
                    val stepObj = step as? JsonObject ?: return@map step
                    if ((stepObj["status"] as? JsonPrimitive)?.contentOrNull == "active") {
                        changed = true
                        JsonObject(stepObj + ("status" to JsonPrimitive("complete")))
                    } else {
                        step
                    }
                })
            }
            else -> value
        }
    })
    return if (changed) copy(data = settled) else this
}

private inline fun <reified T : Part> Message.upsert(id: String, create: () -> T, update: (T) -> T): Message {
    val index = parts.indexOfFirst { it is T && it.id == id }
    return if (index < 0) copy(parts = parts + create())
    else copy(parts = parts.toMutableList().also { it[index] = update(it[index] as T) })
}

private inline fun <reified T : Part> Message.updateExisting(id: String, update: (T) -> T): Message {
    val index = parts.indexOfFirst { it is T && it.id == id }
    return if (index < 0) this
    else copy(parts = parts.toMutableList().also { it[index] = update(it[index] as T) })
}

package dev.ai.elements.core.agent

import dev.ai.elements.core.agent.AgentTool
import dev.ai.elements.core.agent.ToolCallContext
import dev.ai.elements.core.chat.ChatEvent
import dev.ai.elements.core.chat.ToolApprover
import dev.ai.elements.core.http.BackendJson
import dev.ai.elements.core.model.FilePart
import dev.ai.elements.core.model.Message
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.flow.FlowCollector
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/** Text fed back to the model when the user denies a tool call. */
internal const val DENIED_RESULT = "The user denied this tool call. Do not retry it; continue without it."

/**
 * Execute one tool call of an agent loop, emitting the tool events. Tools with
 * [AgentTool.requiresApproval] wait for [approver] first: a denial (with the
 * user's reason) goes back to the model, edited arguments replace the proposed
 * ones. While the tool runs,
 * what it reports through [ToolCallContext] (interim output, a nested agent
 * run) is streamed as [ChatEvent.ToolOutput] (preliminary) and
 * [ChatEvent.SubagentUpdate].
 *
 * Public for agent runtimes that run their own loop and plug into AI Elements
 * (e.g. `ai-elements-koog`), so tool calls look and behave the same everywhere.
 *
 * @return the text fed back to the model.
 */
suspend fun FlowCollector<ChatEvent>.runTool(
    tools: List<AgentTool>,
    approver: ToolApprover,
    id: String,
    name: String,
    rawArgs: String,
): String = runToolWithContent(tools, approver, id, name, rawArgs).text

/**
 * What a tool call gives the model: its [text] result and the [content] it returned for the model
 * ([ToolCallContext.content]; Pydantic AI `ToolReturn.content`), which a model loop sends in a user
 * message after the tool results.
 */
data class ToolResult(val text: String, val content: List<FilePart> = emptyList())

/** [runTool], with the content the tool returned for the model. */
suspend fun FlowCollector<ChatEvent>.runToolWithContent(
    tools: List<AgentTool>,
    approver: ToolApprover,
    id: String,
    name: String,
    rawArgs: String,
): ToolResult {
    verifyDelivery()
    val tool = tools.firstOrNull { it.name == name }
    val args = runCatching {
        if (rawArgs.isBlank()) JsonObject(emptyMap()) else BackendJson.parseToJsonElement(rawArgs).jsonObject
    }
    val parsed = args.getOrNull()
    emit(
        ChatEvent.ToolInputAvailable(
            id, name, rawArgs.ifBlank { "{}" },
            title = parsed?.let { tool?.titleFor(it) } ?: tool?.title,
            kind = parsed?.let { tool?.kindFor(it) },
            source = tool?.source,
            category = parsed?.let { tool?.categoryFor(it) },
            location = parsed?.let { tool?.locationFor(it) },
        ),
    )
    var executed: JsonObject? = null
    var failed = false
    val result = try {
        requireNotNull(tool) { "Unknown tool: $name" }
        var arguments = args.getOrElse { throw IllegalArgumentException("Invalid JSON arguments: ${it.message}") }
        if (tool.requiresApproval) {
            emit(ChatEvent.ToolApprovalRequest(id))
            verifyDelivery()
            val decision = approver.decide(id)
            verifyDelivery()
            if (!decision.approved) {
                emit(ChatEvent.ToolDenied(id, decision.reason))
                return ToolResult(decision.reason?.let { "$DENIED_RESULT Reason: $it" } ?: DENIED_RESULT)
            }
            decision.editedInput?.let { edited ->
                arguments = edited
                emit(ChatEvent.ToolInputAvailable(id, name, edited.toString(), title = tool.titleFor(edited), kind = tool.kindFor(edited), source = tool.source, category = tool.categoryFor(edited), location = tool.locationFor(edited)))
            }
            emit(ChatEvent.ToolApproved(id))
        }
        executed = arguments
        executeReporting(tool, arguments, id, approver).also {
            verifyDelivery()
            emit(ChatEvent.ToolOutput(id, it.text))
        }
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        verifyDelivery()
        failed = true
        val message = e.message ?: e::class.simpleName.orEmpty()
        emit(ChatEvent.ToolError(id, message))
        ToolResult("Error: $message")
    }
    // Do not turn a deliberate stop into a retryable tool error. Emit the terminal event first.
    verifyDelivery()
    if (executed != null) currentCoroutineContext()[ToolResultObserver]?.onResult?.invoke(name, executed, result, failed)
    return result
}

/**
 * Runs the tool in a child coroutine carrying its [ToolCallContext] and
 * relays its updates from this (the flow's) coroutine — a flow may only emit
 * from the coroutine collecting it.
 */
private suspend fun FlowCollector<ChatEvent>.executeReporting(
    tool: AgentTool,
    arguments: JsonObject,
    id: String,
    approver: ToolApprover,
): ToolResult = coroutineScope {
    // Keep one ordered event stream without adding cases to the public sealed Update type.
    val events = Channel<ChatEvent>(Channel.BUFFERED)
    val content = java.util.Collections.synchronizedList(mutableListOf<FilePart>())
    val gate = currentCoroutineContext()[DeliveryCheck]
    val context = ToolCallContext(id, gate?.guard(approver) ?: approver, sourceSink = {
        gate?.verify()
        events.send(it)
    }) { update ->
        gate?.verify()
        val event = when (update) {
            is ToolCallContext.Update.Preliminary -> ChatEvent.ToolOutput(id, update.output, preliminary = true)
            is ToolCallContext.Update.Subagent -> ChatEvent.SubagentUpdate(id, update.message)
            is ToolCallContext.Update.Data -> ChatEvent.Data(update.id, update.name, update.data)
            is ToolCallContext.Update.File -> {
                if (update.forModel) content += FilePart(update.id, update.mediaType, update.url)
                ChatEvent.File(update.id, update.mediaType, update.url)
            }
        }
        events.send(event)
    }
    val result = async(context) {
        try {
            gate?.verify()
            tool.execute(arguments)
        } finally {
            events.close()
        }
    }
    for (event in events) {
        gate?.verify()
        emit(event)
    }
    ToolResult(result.await(), content)
}

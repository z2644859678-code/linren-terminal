package dev.ai.elements.core.provider.openai

import dev.ai.elements.core.agent.AgentTool
import dev.ai.elements.core.chat.ChatBackend
import dev.ai.elements.core.chat.ChatBackendException
import dev.ai.elements.core.chat.ChatEvent
import dev.ai.elements.core.chat.ToolApprover
import dev.ai.elements.core.http.BackendJson
import dev.ai.elements.core.http.DefaultHttpClient
import dev.ai.elements.core.http.errorMessage
import dev.ai.elements.core.http.int
import dev.ai.elements.core.http.jsonPost
import dev.ai.elements.core.http.obj
import dev.ai.elements.core.http.sse
import dev.ai.elements.core.http.str
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.hasContent
import dev.ai.elements.core.model.images
import dev.ai.elements.core.model.inlineModelContext
import dev.ai.elements.core.provider.ToolInvocation
import dev.ai.elements.core.provider.ToolSteps
import dev.ai.elements.core.provider.ToolBatch
import dev.ai.elements.core.provider.recordUsage
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.FlowCollector
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.addJsonObject
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject
import okhttp3.OkHttpClient
import java.util.UUID

/**
 * Any **OpenAI-compatible** Chat Completions endpoint (OpenAI, CLIProxyAPI,
 * Ollama `/v1`, OpenRouter, Gemini's OpenAI endpoint, LiteLLM, vLLM…).
 *
 * Runs the agent loop on-device: when the model returns `tool_calls`, the
 * matching [AgentTool]s are executed locally (after [approver] for tools that
 * need it) and their results fed back, up to [maxSteps] model calls. Reasoning
 * deltas (`reasoning_content` / `reasoning`) become reasoning parts; image
 * attachments are sent as `image_url` content.
 */
class OpenAiChatBackend(
    private val baseUrl: String,
    private val model: String,
    private val apiKey: String = "",
    private val systemPrompt: String = "",
    private val tools: List<AgentTool> = emptyList(),
    private val approver: ToolApprover = ToolApprover.AlwaysApprove,
    private val maxSteps: Int = 40,
    private val client: OkHttpClient = DefaultHttpClient,
    /** Extra request headers (e.g. a signed-in provider's account header). */
    private val extraHeaders: Map<String, String> = emptyMap(),
) : ChatBackend {

    private class PendingCall(
        var id: String = "",
        val name: StringBuilder = StringBuilder(),
        val args: StringBuilder = StringBuilder(),
        var started: Boolean = false,
        var argsBufferedBeforeStart: Boolean = false,
    )

    private class StepResult(val text: String, val calls: List<PendingCall>)

    /** Apply a provider-supported `reasoning_effort` value to each request in this model's tool loop. */
    fun withReasoningEffort(effort: String): ChatBackend {
        require(effort.isNotBlank())
        return ChatBackend { history -> stream(history, effort) }
    }

    override fun stream(history: List<Message>): Flow<ChatEvent> = stream(history, null)

    private fun stream(history: List<Message>, reasoningEffort: String?): Flow<ChatEvent> = flow {
        val messages = buildJsonArray {
            if (systemPrompt.isNotBlank()) addJsonObject { put("role", "system"); put("content", systemPrompt) }
            history.inlineModelContext().filter { it.hasContent }.forEach { m ->
                addJsonObject {
                    put("role", if (m.role == Role.USER) "user" else "assistant")
                    put("content", m.openAiContent())
                }
            }
        }.toMutableList()

        val steps = ToolSteps.begin(
            "openai-chat", baseUrl, model, systemPrompt, tools, approver, messages,
            enabled = reasoningEffort == null,
        )
        steps.loop(this, model, messages, maxSteps) { input, step ->
            val result = streamStep(input, step, reasoningEffort)
            ToolBatch(result.calls.map { call ->
                ToolInvocation(call.id, call.name.toString(), call.args.toString())
            }) { target, results ->
                target += buildJsonObject {
                    put("role", "assistant")
                    put("content", result.text)
                    putJsonArray("tool_calls") {
                        result.calls.forEach { call ->
                            addJsonObject {
                                put("id", call.id)
                                put("type", "function")
                                putJsonObject("function") {
                                    put("name", call.name.toString())
                                    put("arguments", call.args.toString().ifBlank { "{}" })
                                }
                            }
                        }
                    }
                }
                val content = result.calls.zip(results).flatMap { (call, toolResult) ->
                    target += buildJsonObject {
                        put("role", "tool")
                        put("tool_call_id", call.id)
                        put("content", toolResult.text)
                    }
                    toolResult.content
                }
                // What tools returned for the model (screenshots…) follows as a user message.
                if (content.isNotEmpty()) target += buildJsonObject {
                    put("role", "user")
                    put("content", Message("tool-content", Role.USER, content).openAiContent())
                }
            }
        }
    }.flowOn(Dispatchers.IO)

    /** One model call; returns emitted text and any requested tool calls (empty = final answer). */
    private suspend fun FlowCollector<ChatEvent>.streamStep(
        messages: JsonArray,
        step: Int,
        reasoningEffort: String?,
    ): StepResult {
        val body = buildJsonObject {
            put("model", model)
            if (reasoningEffort != null) put("reasoning_effort", reasoningEffort)
            put("stream", true)
            putJsonObject("stream_options") { put("include_usage", true) }
            put("messages", messages)
            if (tools.isNotEmpty()) put("tools", buildJsonArray { tools.forEach { add(it.toOpenAi()) } })
        }
        val headers = extraHeaders + ("Authorization" to if (apiKey.isBlank()) "" else "Bearer $apiKey")
        val textId = "text-$step-${UUID.randomUUID()}"
        val reasoningId = "reasoning-$step-${UUID.randomUUID()}"
        val stepText = StringBuilder()
        var reasoningOpen = false
        var textOpen = false
        var finishReason: String? = null
        val calls = sortedMapOf<Int, PendingCall>()

        suspend fun startIfReady(call: PendingCall) {
            if (call.started || call.name.isEmpty()) return
            if (call.id.isEmpty()) call.id = "call_${UUID.randomUUID()}"
            call.started = true
            emit(ChatEvent.ToolInputStart(call.id, call.name.toString()))
            if (call.argsBufferedBeforeStart && call.args.isNotEmpty()) {
                call.argsBufferedBeforeStart = false
                emit(ChatEvent.ToolInputDelta(call.id, call.args.toString()))
            }
        }

        client.sse(jsonPost(baseUrl.trimEnd('/') + "/chat/completions", body, headers)).collect { sse ->
            if (sse.data == "[DONE]") return@collect
            val chunk = runCatching { BackendJson.parseToJsonElement(sse.data).jsonObject }.getOrNull() ?: return@collect
            chunk["error"]?.let { throw ChatBackendException(it.errorMessage()) }
            chunk.obj("usage")?.let { usage ->
                val input = usage.int("prompt_tokens")
                val output = usage.int("completion_tokens")
                val cached = usage.obj("prompt_tokens_details")?.int("cached_tokens")
                val reasoning = usage.obj("completion_tokens_details")?.int("reasoning_tokens")
                recordUsage(
                    inputTokens = input?.toLong(),
                    outputTokens = output?.toLong(),
                    cachedInputTokens = cached?.toLong(),
                    reasoningTokens = reasoning?.toLong(),
                )
                if (input != null || output != null) {
                    emit(ChatEvent.Usage(input ?: 0, output ?: 0))
                }
            }
            val choice = (chunk["choices"] as? JsonArray)?.firstOrNull()?.jsonObject ?: return@collect
            choice.str("finish_reason")?.takeIf { it.isNotEmpty() }?.let { finishReason = it }
            val delta = choice.obj("delta") ?: return@collect

            val reasoning = delta.str("reasoning_content") ?: delta.str("reasoning")
            if (!reasoning.isNullOrEmpty()) {
                reasoningOpen = true
                emit(ChatEvent.ReasoningDelta(reasoningId, reasoning))
            }
            val content = delta.str("content")
            if (!content.isNullOrEmpty()) {
                if (reasoningOpen) { reasoningOpen = false; emit(ChatEvent.ReasoningEnd(reasoningId)) }
                textOpen = true
                stepText.append(content)
                emit(ChatEvent.TextDelta(textId, content))
            }
            (delta["tool_calls"] as? JsonArray)?.forEach { element ->
                val tc = element.jsonObject
                val index = tc.int("index") ?: calls.size
                val fn = tc.obj("function")
                val call = calls.getOrPut(index) { PendingCall() }
                tc.str("id")?.takeIf { it.isNotEmpty() }?.let { call.id = it }
                fn?.str("name")?.takeIf { it.isNotEmpty() }?.let { chunkName ->
                    if (call.id.isEmpty()) call.id = "call_${UUID.randomUUID()}"
                    call.name.append(chunkName)
                }
                fn?.str("arguments")?.takeIf { it.isNotEmpty() }?.let { args ->
                    call.args.append(args)
                    if (call.started) {
                        emit(ChatEvent.ToolInputDelta(call.id, args))
                    } else if (call.name.isNotEmpty()) {
                        // Defer start until arguments arrive (or stream end) so split function names stay intact.
                        call.argsBufferedBeforeStart = true
                        startIfReady(call)
                    } else {
                        call.argsBufferedBeforeStart = true
                    }
                }
            }
        }
        calls.values.forEach { startIfReady(it) }
        if (reasoningOpen) emit(ChatEvent.ReasoningEnd(reasoningId))
        if (textOpen) emit(ChatEvent.TextEnd(textId))
        val validCalls = calls.values.filter { it.name.isNotEmpty() }
        if (finishReason == "length") {
            if (validCalls.isNotEmpty()) {
                throw ChatBackendException("Model output reached the length limit before completing tool call arguments.")
            }
            if (stepText.isEmpty()) {
                throw ChatBackendException("Model output reached the length limit before producing a reply.")
            }
        }
        return StepResult(stepText.toString(), validCalls)
    }
}

internal fun AgentTool.toOpenAi() = buildJsonObject {
    put("type", "function")
    putJsonObject("function") {
        put("name", name)
        put("description", description)
        put("parameters", parameters)
    }
}

/** Plain string content, or a parts array when the message carries images. */
internal fun Message.openAiContent(): JsonElement {
    if (images.isEmpty()) return JsonPrimitive(text)
    return buildJsonArray {
        if (text.isNotBlank()) addJsonObject { put("type", "text"); put("text", text) }
        images.forEach { image ->
            addJsonObject {
                put("type", "image_url")
                putJsonObject("image_url") { put("url", image.url) }
            }
        }
    }
}

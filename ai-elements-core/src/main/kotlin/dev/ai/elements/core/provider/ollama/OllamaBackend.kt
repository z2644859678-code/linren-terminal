package dev.ai.elements.core.provider.ollama

import dev.ai.elements.core.agent.AgentTool
import dev.ai.elements.core.chat.ChatBackend
import dev.ai.elements.core.chat.ChatBackendException
import dev.ai.elements.core.chat.ChatEvent
import dev.ai.elements.core.chat.ToolApprover
import dev.ai.elements.core.http.DefaultHttpClient
import dev.ai.elements.core.http.int
import dev.ai.elements.core.http.jsonPost
import dev.ai.elements.core.http.ndjson
import dev.ai.elements.core.http.obj
import dev.ai.elements.core.http.str
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.hasContent
import dev.ai.elements.core.model.images
import dev.ai.elements.core.model.inlineModelContext
import dev.ai.elements.core.provider.openai.toOpenAi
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
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.addJsonObject
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import okhttp3.OkHttpClient
import java.util.UUID

/**
 * Ollama's **native** chat API (`POST /api/chat`, newline-delimited JSON).
 * Unlike its `/v1` OpenAI shim it exposes `think` (reasoning) directly and
 * takes images as raw base64. The agent loop runs on-device.
 */
class OllamaBackend(
    private val baseUrl: String,
    private val model: String,
    private val systemPrompt: String = "",
    private val tools: List<AgentTool> = emptyList(),
    private val approver: ToolApprover = ToolApprover.AlwaysApprove,
    private val think: Boolean = true,
    private val maxSteps: Int = 40,
    private val client: OkHttpClient = DefaultHttpClient,
) : ChatBackend {

    private class Call(val id: String, val name: String, val arguments: JsonObject)

    override fun stream(history: List<Message>): Flow<ChatEvent> = flow {
        val messages = buildJsonArray {
            if (systemPrompt.isNotBlank()) addJsonObject { put("role", "system"); put("content", systemPrompt) }
            history.inlineModelContext().filter { it.hasContent }.forEach { m ->
                addJsonObject {
                    put("role", if (m.role == Role.USER) "user" else "assistant")
                    put("content", m.text)
                    val images = m.images.mapNotNull { it.base64Data }
                    if (images.isNotEmpty()) putJsonArray("images") { images.forEach { add(JsonPrimitive(it)) } }
                }
            }
        }.toMutableList()

        val steps = ToolSteps.begin("ollama", baseUrl, model, systemPrompt, tools, approver, messages)
        steps.loop(this, model, messages, maxSteps) { input, step ->
            val calls = streamStep(input, step)
            ToolBatch(calls.map { call ->
                ToolInvocation(call.id, call.name, call.arguments.toString())
            }) { target, results ->
                target += buildJsonObject {
                    put("role", "assistant")
                    put("content", "")
                    putJsonArray("tool_calls") {
                        calls.forEach { call ->
                            addJsonObject {
                                put("function", buildJsonObject {
                                    put("name", call.name)
                                    put("arguments", call.arguments)
                                })
                            }
                        }
                    }
                }
                val content = calls.zip(results).flatMap { (call, result) ->
                    target += buildJsonObject {
                        put("role", "tool")
                        put("tool_name", call.name)
                        put("content", result.text)
                    }
                    result.content
                }
                // What tools returned for the model (screenshots…) follows as a user message.
                val images = content.mapNotNull { it.base64Data }
                if (images.isNotEmpty()) target += buildJsonObject {
                    put("role", "user")
                    put("content", "")
                    putJsonArray("images") { images.forEach { add(JsonPrimitive(it)) } }
                }
            }
        }
    }.flowOn(Dispatchers.IO)

    private suspend fun FlowCollector<ChatEvent>.streamStep(messages: JsonArray, step: Int): List<Call> {
        val body = buildJsonObject {
            put("model", model)
            put("stream", true)
            put("think", think)
            put("messages", messages)
            if (tools.isNotEmpty()) put("tools", buildJsonArray { tools.forEach { add(it.toOpenAi()) } })
        }
        val textId = "text-$step-${UUID.randomUUID()}"
        val reasoningId = "reasoning-$step-${UUID.randomUUID()}"
        var reasoningOpen = false
        var textOpen = false
        val calls = mutableListOf<Call>()

        client.ndjson(jsonPost(baseUrl.trimEnd('/') + "/api/chat", body, emptyMap())).collect { chunk ->
            chunk.str("error")?.let { throw ChatBackendException(it) }
            val message = chunk.obj("message")
            message?.str("thinking")?.takeIf { it.isNotEmpty() }?.let {
                reasoningOpen = true
                emit(ChatEvent.ReasoningDelta(reasoningId, it))
            }
            message?.str("content")?.takeIf { it.isNotEmpty() }?.let {
                if (reasoningOpen) { reasoningOpen = false; emit(ChatEvent.ReasoningEnd(reasoningId)) }
                textOpen = true
                emit(ChatEvent.TextDelta(textId, it))
            }
            (message?.get("tool_calls") as? JsonArray)?.forEach { element ->
                val tc = element.jsonObject
                val fn = tc.obj("function") ?: return@forEach
                val call = Call(
                    id = tc.str("id") ?: "call_${UUID.randomUUID()}",
                    name = fn.str("name").orEmpty(),
                    arguments = fn.obj("arguments") ?: JsonObject(emptyMap()),
                )
                calls += call
                emit(ChatEvent.ToolInputStart(call.id, call.name))
            }
            if (chunk["done"] == JsonPrimitive(true)) {
                val input = chunk.int("prompt_eval_count")
                val output = chunk.int("eval_count")
                if (input != null || output != null) {
                    recordUsage(inputTokens = input?.toLong(), outputTokens = output?.toLong())
                    emit(ChatEvent.Usage(input ?: 0, output ?: 0))
                }
            }
        }
        if (reasoningOpen) emit(ChatEvent.ReasoningEnd(reasoningId))
        if (textOpen) emit(ChatEvent.TextEnd(textId))
        return calls
    }
}

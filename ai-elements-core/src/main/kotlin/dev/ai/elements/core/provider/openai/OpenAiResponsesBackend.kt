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
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.FlowCollector
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.addJsonObject
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import okhttp3.OkHttpClient
import okhttp3.RequestBody
import okio.BufferedSink

/**
 * The **OpenAI Responses API** (`POST /responses`, streaming) — OpenAI's
 * current agent-oriented API, also served by Ollama and several gateways.
 *
 * Stateless (`store: false`): every step resends the conversation plus the
 * previous steps' output items (reasoning items with `encrypted_content`,
 * `function_call`s) and `function_call_output`s, so reasoning models keep
 * their chain of thought across tool calls.
 */
class OpenAiResponsesBackend(
    private val baseUrl: String,
    private val model: String,
    private val apiKey: String = "",
    private val instructions: String = "",
    private val tools: List<AgentTool> = emptyList(),
    private val approver: ToolApprover = ToolApprover.AlwaysApprove,
    private val maxSteps: Int = 40,
    private val client: OkHttpClient = DefaultHttpClient,
    /** Extra request headers (e.g. a signed-in provider's account header). */
    private val extraHeaders: Map<String, String> = emptyMap(),
) : ChatBackend {

    /** Apply a provider-supported reasoning effort to each request in this model's tool loop. */
    fun withReasoningEffort(effort: String): ChatBackend {
        require(effort.isNotBlank())
        return ChatBackend { history -> stream(history, effort) }
    }

    /**
     * Opt in on a verified Responses endpoint. Only one search implementation can be active.
     * [Web search](https://developers.openai.com/api/docs/guides/tools-web-search) runs server-side.
     * [max_tool_calls](https://developers.openai.com/api/reference/resources/responses/methods/create)
     * is a per-response cap. An interrupted native stream must not trigger a local retry.
     */
    fun withWebSearch(search: ResponsesWebSearch, reasoningEffort: String? = null): ChatBackend {
        require(reasoningEffort == null || reasoningEffort.isNotBlank())
        require(tools.none { it.name == "web_search" }) { "Choose native or external search, never both." }
        return ChatBackend { history -> stream(history, reasoningEffort, search) }
    }

    override fun stream(history: List<Message>): Flow<ChatEvent> = stream(history, null)

    private fun stream(history: List<Message>, effort: String?, policy: ResponsesWebSearch? = null): Flow<ChatEvent> = flow {
        val search = policy?.start()
        val input = history.inlineModelContext().filter { it.hasContent }.map { it.toInputItem() }.toMutableList()
        val steps = ToolSteps.begin("responses", baseUrl, model, instructions, tools, approver, input, enabled = search == null && effort == null)
        steps.loop(this, model, input, maxSteps) { request, _ ->
            val output = streamStep(request, effort, search)
            val calls = output.filter { it.str("type") == "function_call" }
            ToolBatch(calls.map { call ->
                ToolInvocation(call.str("call_id").orEmpty(), call.str("name").orEmpty(), call.str("arguments").orEmpty())
            }) { target, results ->
                // Echo reasoning + function_call items back, then the tool outputs.
                target += output.filter {
                    it.str("type") in setOf("reasoning", "function_call") ||
                        (search != null && it.str("type") == "web_search_call")
                }
                val content = calls.zip(results).flatMap { (call, result) ->
                    target += buildJsonObject {
                        put("type", "function_call_output")
                        put("call_id", call.str("call_id").orEmpty())
                        put("output", result.text)
                    }
                    result.content
                }
                // What tools returned for the model (screenshots…) follows as a user message.
                if (content.isNotEmpty()) target += Message("tool-content", Role.USER, content).toInputItem()
            }
        }
    }.flowOn(Dispatchers.IO)

    /** One model call; returns the completed output items. */
    private suspend fun FlowCollector<ChatEvent>.streamStep(
        input: JsonArray, effort: String?, search: ResponsesSearchRun?,
    ): List<JsonObject> {
        val native = search?.let { NativeStep(it, this) }
        val remaining = search?.requestLimit() ?: 0
        val body = buildJsonObject {
            put("model", model)
            if (effort != null) put("reasoning", buildJsonObject { put("effort", effort) })
            put("stream", true)
            put("store", false)
            putJsonArray("include") { add(JsonPrimitive("reasoning.encrypted_content")) }
            if (instructions.isNotBlank()) put("instructions", instructions)
            put("input", input)
            if (remaining > 0) put("max_tool_calls", remaining)
            if (tools.isNotEmpty() || remaining > 0) put("tools", buildJsonArray {
                if (remaining > 0) add(requireNotNull(search).policy.tool)
                tools.forEach { tool ->
                    addJsonObject {
                        put("type", "function")
                        put("name", tool.name)
                        put("description", tool.description)
                        put("parameters", tool.parameters)
                    }
                }
            })
        }
        val headers = extraHeaders + ("Authorization" to if (apiKey.isBlank()) "" else "Bearer $apiKey")
        val output = mutableListOf<JsonObject>()
        /** function_call item id → call_id (argument deltas are keyed by item id). */
        val callIds = mutableMapOf<String, String>()
        val openText = mutableSetOf<String>()
        val openReasoning = mutableSetOf<String>()

        var complete = false
        val transport = if (native == null) client else client.newBuilder()
            .retryOnConnectionFailure(false).followRedirects(false)
            .apply { if (client.callTimeoutMillis == 0) callTimeout(120, java.util.concurrent.TimeUnit.SECONDS) }
            .build()
        val request = jsonPost(baseUrl.trimEnd('/') + "/responses", body, headers)
        // OkHttp can follow a 503 Retry-After: 0 even with connection recovery disabled.
        // A hosted search might already have run, so the body must also be one-shot.
        val outbound = if (native == null) request else {
            val payload = requireNotNull(request.body)
            request.newBuilder().post(object : RequestBody() {
                override fun isOneShot() = true
                override fun contentType() = payload.contentType()
                override fun contentLength() = payload.contentLength()
                override fun writeTo(sink: BufferedSink) = payload.writeTo(sink)
            }).build()
        }
        currentCoroutineContext().ensureActive()
        transport.sse(outbound).collect { sse ->
            if (sse.data == "[DONE]" || (native != null && complete)) return@collect
            val event = runCatching { BackendJson.parseToJsonElement(sse.data).jsonObject }.getOrNull()
            if (event == null) {
                if (native != null) throw ChatBackendException("Malformed native response event.")
                return@collect
            }
            val itemId = event.str("item_id").orEmpty()
            val textId = native?.textId(itemId, event.int("content_index")) ?: itemId
            when (event.str("type") ?: sse.event) {
                "response.output_text.delta" -> {
                    openText += textId
                    val delta = event.str("delta").orEmpty()
                    native?.delta(textId, delta)
                    emit(ChatEvent.TextDelta(textId, delta))
                }
                "response.output_text.done" -> if (openText.remove(textId)) emit(ChatEvent.TextEnd(textId))
                "response.output_text.annotation.added" -> event.obj("annotation")?.let { native?.citation(textId, it) }
                "response.web_search_call.in_progress", "response.web_search_call.searching" -> native?.started(itemId)
                "response.reasoning_summary_text.delta", "response.reasoning_text.delta" -> {
                    openReasoning += itemId
                    emit(ChatEvent.ReasoningDelta(itemId, event.str("delta").orEmpty()))
                }
                "response.output_item.added" -> event.obj("item")?.let { item ->
                    if (item.str("type") == "web_search_call") native?.started(item.str("id").orEmpty())
                    if (item.str("type") == "function_call") {
                        val callId = item.str("call_id").orEmpty()
                        callIds[item.str("id").orEmpty()] = callId
                        emit(ChatEvent.ToolInputStart(callId, item.str("name").orEmpty()))
                    }
                }
                "response.function_call_arguments.delta" -> callIds[itemId]?.let {
                    emit(ChatEvent.ToolInputDelta(it, event.str("delta").orEmpty()))
                }
                "response.output_item.done" -> event.obj("item")?.let { item ->
                    val id = item.str("id").orEmpty()
                    if (native == null || output.none { it.str("id") == id }) {
                        output += item
                        native?.done(item)
                    }
                    if (item.str("type") == "reasoning" && openReasoning.remove(id)) emit(ChatEvent.ReasoningEnd(id))
                }
                "response.completed" -> if (!complete) {
                    val response = event.obj("response") ?: if (native != null) {
                        throw ChatBackendException("Missing completed response.")
                    } else return@collect
                    if (native != null) {
                        (response["output"] as? JsonArray)?.filterIsInstance<JsonObject>()?.forEach { item ->
                            if (output.none { it.str("id") == item.str("id") }) output += item
                            native.done(item)
                        }
                        native.complete()
                    }
                    complete = true
                    response.obj("usage")?.let { usage ->
                        val input = usage.int("input_tokens")
                        val output = usage.int("output_tokens")
                        val cached = usage.obj("input_tokens_details")?.int("cached_tokens")
                        val reasoning = usage.obj("output_tokens_details")?.int("reasoning_tokens")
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
                }
                "response.incomplete" -> if (native != null) throw ChatBackendException("Incomplete native response.")
                "response.failed" -> throw ChatBackendException(
                    event.obj("response")?.obj("error")?.errorMessage() ?: "Response failed",
                )
                "error" -> throw ChatBackendException(event.str("message") ?: event.obj("error")?.errorMessage() ?: "Stream error")
            }
        }
        if (native != null && !complete) throw ChatBackendException("Native response ended without completion.")
        openReasoning.forEach { emit(ChatEvent.ReasoningEnd(it)) }
        openText.forEach { emit(ChatEvent.TextEnd(it)) }
        return output
    }

    private fun Message.toInputItem(): JsonElement = buildJsonObject {
        put("role", if (role == Role.USER) "user" else "assistant")
        if (images.isEmpty() || role != Role.USER) {
            put("content", text)
        } else {
            putJsonArray("content") {
                if (text.isNotBlank()) addJsonObject { put("type", "input_text"); put("text", text) }
                images.forEach { image ->
                    addJsonObject {
                        put("type", "input_image")
                        put("image_url", image.url)
                    }
                }
            }
        }
    }
}

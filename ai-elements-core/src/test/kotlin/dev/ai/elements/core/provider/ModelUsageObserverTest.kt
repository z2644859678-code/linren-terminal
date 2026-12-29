package dev.ai.elements.core.provider

import com.sun.net.httpserver.HttpServer
import dev.ai.elements.core.chat.ChatBackend
import dev.ai.elements.core.chat.ChatEvent
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.provider.anthropic.AnthropicBackend
import dev.ai.elements.core.provider.gemini.GeminiBackend
import dev.ai.elements.core.provider.ollama.OllamaBackend
import dev.ai.elements.core.provider.openai.OpenAiChatBackend
import dev.ai.elements.core.provider.openai.OpenAiResponsesBackend
import java.net.InetSocketAddress
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** Verifies [ModelRequestObserver.detailed] across all five direct backends and event fallback. */
class ModelUsageObserverTest {
    private lateinit var server: HttpServer
    private val responses = ArrayDeque<Pair<String, String>>()
    private val base get() = "http://127.0.0.1:${server.address.port}"
    private val history = listOf(Message("u1", Role.USER, listOf(TextPart("t1", "hi"))))

    @Before
    fun setUp() {
        server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/") { exchange ->
            exchange.requestBody.use { it.copyTo(java.io.OutputStream.nullOutputStream()) }
            val (type, body) = synchronized(responses) { responses.removeFirst() }
            val bytes = body.toByteArray()
            exchange.responseHeaders.add("Content-Type", type)
            exchange.sendResponseHeaders(200, bytes.size.toLong())
            exchange.responseBody.use { it.write(bytes) }
        }
        server.start()
    }

    @After
    fun tearDown() = server.stop(0)

    private fun respond(body: String, type: String = "text/event-stream") {
        responses.addLast(type to body.trimIndent())
    }

    private fun runObserved(backend: ChatBackend): Pair<List<ChatEvent>, List<ModelUsage>> {
        val observed = mutableListOf<ModelUsage>()
        val observer = ModelRequestObserver.detailed { _ -> { usage -> observed += usage } }
        val events = runBlocking { backend.stream(history).flowOn(observer).toList() }
        return events to observed
    }

    @Test fun openAiChatDistinguishesAbsentEmptyZeroAndCacheBreakdown() {
        respond("data: {\"choices\":[]}\n\ndata: [DONE]\n\n")
        respond("data: {\"choices\":[],\"usage\":{}}\n\ndata: [DONE]\n\n")
        respond("data: {\"choices\":[],\"usage\":{\"prompt_tokens\":0,\"completion_tokens\":0}}\n\ndata: [DONE]\n\n")
        respond(
            "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":11,\"completion_tokens\":7," +
                "\"prompt_tokens_details\":{\"cached_tokens\":8},\"completion_tokens_details\":{\"reasoning_tokens\":3}}}\n\ndata: [DONE]\n\n",
        )
        val backend = OpenAiChatBackend(base, "m")

        val (absentEvents, absent) = runObserved(backend)
        assertTrue(absentEvents.filterIsInstance<ChatEvent.Usage>().isEmpty())
        assertEquals(ModelUsage(usageReported = false), absent.single())

        val (emptyEvents, empty) = runObserved(backend)
        assertTrue(emptyEvents.filterIsInstance<ChatEvent.Usage>().isEmpty())
        assertEquals(ModelUsage(usageReported = true), empty.single())

        val (zeroEvents, zero) = runObserved(backend)
        assertEquals(listOf(ChatEvent.Usage(0, 0)), zeroEvents.filterIsInstance<ChatEvent.Usage>())
        assertEquals(ModelUsage(inputTokens = 0L, outputTokens = 0L, usageReported = true), zero.single())

        val (detailEvents, detail) = runObserved(backend)
        assertEquals(listOf(ChatEvent.Usage(11, 7)), detailEvents.filterIsInstance<ChatEvent.Usage>())
        assertEquals(
            ModelUsage(
                inputTokens = 11L,
                outputTokens = 7L,
                cachedInputTokens = 8L,
                reasoningTokens = 3L,
                usageReported = true,
            ),
            detail.single(),
        )
    }

    @Test fun openAiResponsesRecordsCacheAndReasoningDetails() {
        respond(
            """
            data: {"type":"response.completed","response":{"output":[],"usage":{"input_tokens":20,"output_tokens":9,"input_tokens_details":{"cached_tokens":12},"output_tokens_details":{"reasoning_tokens":4}}}}

            """.trimIndent(),
        )
        val (events, observed) = runObserved(OpenAiResponsesBackend(base, "m"))
        assertEquals(listOf(ChatEvent.Usage(20, 9)), events.filterIsInstance<ChatEvent.Usage>())
        assertEquals(
            ModelUsage(
                inputTokens = 20L,
                outputTokens = 9L,
                cachedInputTokens = 12L,
                reasoningTokens = 4L,
                usageReported = true,
            ),
            observed.single(),
        )
    }

    @Test fun anthropicPreservesExplicitZeroAndCacheFieldsAndSkipsMissingOutput() {
        respond(
            """
            event: message_start
            data: {"type":"message_start","message":{"usage":{"input_tokens":0,"cache_read_input_tokens":120,"cache_creation_input_tokens":15}}}

            event: message_delta
            data: {"type":"message_delta","usage":{}}

            """.trimIndent(),
        )
        val (events, observed) = runObserved(AnthropicBackend(base, "claude", "k"))
        assertEquals(listOf(ChatEvent.Usage(0, 0)), events.filterIsInstance<ChatEvent.Usage>())
        assertEquals(
            ModelUsage(
                inputTokens = 0L,
                outputTokens = null,
                cachedInputTokens = 120L,
                cacheCreationInputTokens = 15L,
                usageReported = true,
            ),
            observed.single(),
        )
    }

    @Test fun geminiRecordsCacheAndRejectsNegativeComponentMaskedByThoughts() {
        respond(
            """
            data: {"candidates":[{"content":{"role":"model","parts":[{"text":"ok"}]}}],"usageMetadata":{"promptTokenCount":14,"candidatesTokenCount":4,"thoughtsTokenCount":6,"cachedContentTokenCount":5}}

            """.trimIndent(),
        )
        respond(
            """
            data: {"candidates":[{"content":{"role":"model","parts":[{"text":"bad"}]}}],"usageMetadata":{"promptTokenCount":10,"candidatesTokenCount":-5,"thoughtsTokenCount":10}}

            """.trimIndent(),
        )
        val backend = GeminiBackend(base, "gemini-x", "k")

        val (okEvents, ok) = runObserved(backend)
        assertEquals(listOf(ChatEvent.Usage(14, 10)), okEvents.filterIsInstance<ChatEvent.Usage>())
        assertEquals(
            ModelUsage(
                inputTokens = 14L,
                outputTokens = 10L,
                cachedInputTokens = 5L,
                reasoningTokens = 6L,
                usageReported = true,
            ),
            ok.single(),
        )

        val (_, invalid) = runObserved(backend)
        assertFalse(invalid.single().valid)
        assertNull(invalid.single().outputTokens)
    }

    @Test fun ollamaOmitsFakeUsageWhenCountsAreMissing() {
        respond("{\"message\":{\"role\":\"assistant\",\"content\":\"hi\"},\"done\":true}\n", type = "application/x-ndjson")
        respond(
            "{\"message\":{\"role\":\"assistant\",\"content\":\"hi\"},\"done\":true,\"prompt_eval_count\":7,\"eval_count\":2}\n",
            type = "application/x-ndjson",
        )
        val backend = OllamaBackend(base, "qwen3")

        val (missingEvents, missing) = runObserved(backend)
        assertTrue(missingEvents.filterIsInstance<ChatEvent.Usage>().isEmpty())
        assertEquals(ModelUsage(usageReported = false), missing.single())

        val (presentEvents, present) = runObserved(backend)
        assertEquals(listOf(ChatEvent.Usage(7, 2)), presentEvents.filterIsInstance<ChatEvent.Usage>())
        assertEquals(ModelUsage(inputTokens = 7L, outputTokens = 2L, usageReported = true), present.single())
    }

    @Test fun customCollectorFallsBackToChatEventUsage() = runBlocking<Unit> {
        val observed = mutableListOf<ModelUsage>()
        val observer = ModelRequestObserver.detailed { _ -> { usage -> observed += usage } }
        flow<ChatEvent> {
            modelStep("custom") {
                emit(ChatEvent.Usage(3, 5))
            }
        }.flowOn(observer).toList()
        assertEquals(ModelUsage(inputTokens = 3L, outputTokens = 5L, usageReported = true), observed.single())
    }
}

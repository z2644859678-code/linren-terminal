package dev.ai.elements.core.protocol

import com.sun.net.httpserver.HttpServer
import dev.ai.elements.core.agent.BuiltinTools
import dev.ai.elements.core.chat.ChatBackend
import dev.ai.elements.core.chat.ChatBackendException
import dev.ai.elements.core.chat.ChatEvent
import dev.ai.elements.core.chat.reduce
import dev.ai.elements.core.model.SourceDetails
import dev.ai.elements.core.model.sourceDetails
import dev.ai.elements.core.model.CitationSpan
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.SourcePart
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.model.ToolCategory
import dev.ai.elements.core.model.citationSpans
import dev.ai.elements.core.protocol.aisdk.UiMessageStreamBackend
import dev.ai.elements.core.provider.openai.OpenAiResponsesBackend
import dev.ai.elements.core.provider.openai.ResponsesWebSearch
import java.net.InetSocketAddress
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Test

class ResponsesSearchTest {
    private lateinit var server: HttpServer
    private val base get() = "http://127.0.0.1:${server.address.port}"
    private val requests = CopyOnWriteArrayList<JsonObject>()
    private val replies = ConcurrentLinkedQueue<String>()
    private val history = listOf(Message("q", Role.USER, listOf(TextPart("t", "Search the web for Kotlin documentation."))))
    private val done = """data: {"type":"response.completed","response":{"usage":{"input_tokens":1,"output_tokens":2}}}"""
    private val localCall = """data: {"type":"response.output_item.done","item":{"type":"function_call","id":"fn","call_id":"calc","name":"calculate","arguments":"{\"expression\":\"2+2\"}"}}"""
    private val search = """data: {"type":"response.output_item.done","item":{"id":"ws","type":"web_search_call","status":"completed","action":{"type":"search","query":"Kotlin"}}}"""
    private fun fixture(name: String) = javaClass.getResource("/fixtures/responses/$name.sse")!!.readText()
    private fun step(vararg items: String) { replies.add(items.joinToString("\n\n") + "\n\n") }
    private fun ChatBackend.run() = runBlocking { stream(history).toList() }
    private fun backend() = OpenAiResponsesBackend(base, "model", tools = BuiltinTools)

    @Before fun start() {
        server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/") { exchange ->
            requests += Json.parseToJsonElement(exchange.requestBody.bufferedReader().readText()).jsonObject
            val reply = replies.poll().orEmpty()
            val body = reply.toByteArray()
            exchange.responseHeaders.add("Content-Type", "text/event-stream")
            if (reply == "busy") exchange.responseHeaders.add("Retry-After", "0")
            exchange.sendResponseHeaders(if (reply == "busy") 503 else 200, body.size.toLong())
            exchange.responseBody.use { it.write(body) }
        }
        server.start()
    }
    @After fun stop() = server.stop(0)

    @Test fun recordedHostedCallAndUsageAreCountedOnce() {
        step(fixture("web-search"))
        val events = backend().withWebSearch(ResponsesWebSearch(2, setOf("kotlinlang.org"), false), "low").run()
        val sent = requests.single()
        assertEquals("2", sent["max_tool_calls"].toString())
        val tool = sent.getValue("tools").jsonArray.map { it.jsonObject }.single { it["type"].toString() == "\"web_search\"" }
        assertEquals("false", tool["external_web_access"].toString())
        assertEquals("""["kotlinlang.org"]""", tool["filters"]!!.jsonObject["allowed_domains"].toString())
        assertTrue(sent.getValue("reasoning").toString().contains("low"))
        assertEquals(1, events.filterIsInstance<ChatEvent.ToolInputStart>().size)
        assertEquals(ToolCategory.SEARCH, events.filterIsInstance<ChatEvent.ToolInputAvailable>().single().category)
        assertEquals(1, events.filterIsInstance<ChatEvent.ToolOutput>().size)
        assertEquals(ChatEvent.Usage(9463, 582), events.filterIsInstance<ChatEvent.Usage>().single())
        assertEquals(ChatEvent.Finish, events.last())
    }

    @Test fun realCitationSurvivesPersistenceWithoutChangingTextOrLeakingMetadataToAnotherBackend() {
        step(fixture("citation"))
        val events = backend().withWebSearch(ResponsesWebSearch()).run()
        val message = events.fold(Message("a", Role.ASSISTANT)) { m, e -> m.reduce(e, 0) }
        val restored = Json.decodeFromString<Message>(Json.encodeToString(Message.serializer(), message))
        val span = restored.citationSpans.single()
        val source = restored.parts.filterIsInstance<SourcePart>().single()
        assertEquals(source.url, span.url)
        assertTrue(restored.text.substring(span.start, span.endExclusive).contains(source.url))
        assertEquals(events.filterIsInstance<ChatEvent.TextDelta>().joinToString("") { it.delta }, restored.text)
        val enriched = restored.reduce(ChatEvent.Metadata(SourceDetails.metadata(listOf(
            SourceDetails(source.url, "local-provider", publishedAt = "2026-01-01"),
        ))), 0)
        assertTrue(enriched.sourceDetails.single().cited)
        step("data: [DONE]")
        runBlocking { UiMessageStreamBackend("$base/api/chat").stream(history + enriched + history).toList() }
        assertFalse(requests.last().toString().contains(SourceDetails.METADATA_KEY))
        assertFalse(requests.last().toString().contains("local-provider"))
        assertFalse(requests.last().toString().contains(CitationSpan.METADATA_KEY))
    }

    @Test fun nativeBudgetRunsAcrossLocalContinuationsAndResetsForTheNextCollection() {
        step(search, localCall, done)
        step(search.replace("\"ws\"", "\"ws2\""), localCall, done)
        step(done)
        step(done)
        val model = backend().withWebSearch(ResponsesWebSearch(2))
        model.run()
        model.run()
        assertEquals(listOf("2", "1", "null", "2"), requests.map { it["max_tool_calls"].toString() })
        assertTrue(requests[1].getValue("input").toString().contains("web_search_call"))
        assertFalse(requests[2].getValue("tools").toString().contains("web_search"))
        assertTrue(requests[2].getValue("tools").toString().contains("calculate"))
    }

    @Test fun noOptInPreservesExistingRequest() {
        step(done)
        backend().run()
        assertFalse(requests.single().toString().contains("web_search"))
        assertFalse("max_tool_calls" in requests.single())
    }

    @Test fun revocationOrTruncationStopsBeforeAnotherRequest() {
        var checks = 0
        step(localCall, done)
        assertTrue(runCatching {
            backend().withWebSearch(ResponsesWebSearch(stillAuthorized = { ++checks <= 2 })).run()
        }.isFailure)
        assertEquals(1, requests.size)
        step(search, localCall)
        assertTrue(runCatching { backend().withWebSearch(ResponsesWebSearch()).run() }.exceptionOrNull() is ChatBackendException)
        assertEquals(2, requests.size)
        assertTrue(runCatching { ResponsesWebSearch(allowedDomains = setOf("https://invalid")) }.isFailure)
        assertTrue(runCatching { backend().withWebSearch(ResponsesWebSearch(reserve = { 0 })).run() }.isFailure)
        assertEquals(2, requests.size)
    }

    @Test fun repeatedReceiptAndUnicodeCitationUseOnlyOneSource() {
        val annotation = """{"type":"url_citation","start_index":1,"end_index":3,"url":"https://example.org","title":"Guide"}"""
        step(search, search,
            """data: {"type":"response.output_text.delta","item_id":"m","delta":"😀资料"}""",
            """data: {"type":"response.output_text.annotation.added","item_id":"m","annotation":$annotation}""",
            """data: {"type":"response.completed","response":{"output":[{"type":"message","id":"m","content":[{"type":"output_text","text":"😀资料","annotations":[$annotation]}]}]}}""")
        val events = backend().withWebSearch(ResponsesWebSearch(1)).run()
        val message = events.fold(Message("answer", Role.ASSISTANT)) { m, e -> m.reduce(e, 0) }
        val span = message.citationSpans.single()
        assertEquals("资料", message.text.substring(span.start, span.endExclusive))
        assertEquals(1, events.filterIsInstance<ChatEvent.SourceUrl>().size)
        assertEquals(1, events.filterIsInstance<ChatEvent.ToolOutput>().size)
    }

    @Test fun transientFailureDoesNotRetryABillableRequest() {
        replies += "busy"
        step(done)
        assertTrue(runCatching { backend().withWebSearch(ResponsesWebSearch()).run() }.isFailure)
        assertEquals(1, requests.size)
    }

    @Test fun liveHostedSearch() {
        val key = System.getenv("OPENAI_API_KEY")
        assumeTrue(System.getenv("LIVE_RESPONSES_SEARCH") == "1" && !key.isNullOrBlank())
        val events = OpenAiResponsesBackend("https://api.openai.com/v1", "gpt-5.4", requireNotNull(key))
            .withWebSearch(ResponsesWebSearch(1)).run()
        assertTrue(events.any { it is ChatEvent.ToolInputAvailable && it.category == ToolCategory.SEARCH })
        assertTrue(events.any { it is ChatEvent.SourceUrl })
    }
}

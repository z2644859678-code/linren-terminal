package dev.ai.elements.core.provider.openai

import dev.ai.elements.core.chat.ChatBackendException
import dev.ai.elements.core.chat.ChatEvent
import dev.ai.elements.core.http.int
import dev.ai.elements.core.http.obj
import dev.ai.elements.core.http.str
import dev.ai.elements.core.model.CitationSpan
import dev.ai.elements.core.model.ToolCategory
import java.net.URI
import kotlinx.coroutines.flow.FlowCollector
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonObject

/**
 * Explicit authorization for provider-executed web search. The provider chooses its queries.
 * Use a client tool instead when each proposed query must be approved before being sent.
 * [allowedDomains] includes subdomains, per the Responses web search filters specification.
 * [reserve] narrows each request's remaining ceiling. After the first request it may return
 * zero to finish without further search. [settle] receives actual calls only for a completed
 * response with a reservation. A failed stream is never settled optimistically.
 * [stillAuthorized] is checked before every request offering search, including after local waits.
 */
class ResponsesWebSearch(
    val maxUses: Int = 3,
    allowedDomains: Set<String> = emptySet(),
    externalWebAccess: Boolean = true,
    internal val reserve: suspend (Int) -> Int = { it },
    internal val settle: suspend (Int) -> Unit = {},
    internal val stillAuthorized: () -> Boolean = { true },
) {
    init {
        require(maxUses > 0)
        require(allowedDomains.size <= 100 && allowedDomains.all { domain ->
            domain.length in 1..253 && domain.split('.').all { label ->
                label.matches(Regex("[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"))
            }
        }) { "Use up to 100 bare domain names." }
    }

    internal val tool = buildJsonObject {
        put("type", "web_search")
        if (!externalWebAccess) put("external_web_access", false)
        if (allowedDomains.isNotEmpty()) putJsonObject("filters") {
            put("allowed_domains", JsonArray(allowedDomains.sorted().map(::JsonPrimitive)))
        }
    }

    internal fun start() = ResponsesSearchRun(this)
}

/** One per collection. max_tool_calls applies to a single response, so reduce it on continuation. */
internal class ResponsesSearchRun(val policy: ResponsesWebSearch) {
    private val completed = mutableSetOf<String>()
    private var available = policy.maxUses
    private var granted = 0
    private var prior = 0
    private var first = true
    private val sources = mutableSetOf<String>()
    private val spans = mutableListOf<CitationSpan>()

    suspend fun requestLimit(): Int {
        if (available == 0) return 0
        if (!policy.stillAuthorized()) throw ChatBackendException("Native search permission changed.")
        granted = policy.reserve(available)
        check(granted in 0..available && (!first || granted > 0)) { "Invalid native search budget." }
        if (!policy.stillAuthorized()) throw ChatBackendException("Native search permission changed.")
        first = false
        prior = completed.size
        available = granted
        return granted
    }

    fun finishCall(id: String) {
        if (available <= 0 || !completed.add(id)) throw ChatBackendException("Invalid native search call or budget exceeded.")
        available--
    }

    suspend fun settle() {
        if (granted > 0) policy.settle(completed.size - prior)
        granted = 0
    }

    /** Responses streaming events: output_text.annotation.added and output_item.done can repeat the same citation. */
    suspend fun annotate(
        sink: FlowCollector<ChatEvent>, id: String, text: String, annotations: List<JsonObject>,
    ) {
        val count = spans.size
        val offsets = text.codePointCount(0, text.length)
        for (annotation in annotations) {
            if (annotation.str("type") != "url_citation") continue
            val url = annotation.str("url") ?: continue
            if (url.length > 4096 || !runCatching {
                    val uri = URI(url)
                    uri.scheme?.lowercase() in setOf("http", "https") && uri.host != null && uri.userInfo == null
                }.getOrDefault(false)) continue
            if (sources.add(url)) {
                sink.emit(ChatEvent.SourceUrl("$id-cite-${sources.size}", url, annotation.str("title")?.takeIf { it.isNotBlank() } ?: url))
            }
            val start = annotation.int("start_index") ?: continue
            val end = annotation.int("end_index") ?: continue
            if (start < 0 || end <= start || end > offsets || spans.size >= 512) continue
            val from = text.offsetByCodePoints(0, start)
            val to = text.offsetByCodePoints(0, end)
            if (spans.none { it.textId == id && it.start == from && it.endExclusive == to && it.url == url }) {
                spans += CitationSpan(id, from, to, url)
            }
        }
        if (spans.size > count) sink.emit(ChatEvent.Metadata(CitationSpan.metadata(spans)))
    }
}

/** Only consumes standard Responses output items. Built-in calls are receipts, never local invocations. */
internal class NativeStep(private val run: ResponsesSearchRun, private val sink: FlowCollector<ChatEvent>) {
    private val started = mutableSetOf<String>()
    private val finished = mutableSetOf<String>()
    private val annotations = mutableMapOf<String, MutableList<JsonObject>>()
    private val text = mutableMapOf<String, StringBuilder>()

    fun textId(id: String, index: Int?) = if (index == null || index == 0) id else "$id-content-$index"

    fun delta(id: String, chunk: String) {
        text.getOrPut(id) { StringBuilder() }.append(chunk)
    }

    fun citation(id: String, annotation: JsonObject) {
        annotations.getOrPut(id) { mutableListOf() }.add(annotation)
    }

    suspend fun started(id: String) {
        if (id.isBlank()) throw ChatBackendException("Missing web search call ID.")
        if (started.add(id)) sink.emit(ChatEvent.ToolInputStart(id, "web_search", "Web search"))
    }

    suspend fun done(item: JsonObject) {
        val id = item.str("id").orEmpty()
        when (item.str("type")) {
            "web_search_call" -> {
                started(id)
                if (!finished.add(id)) return
                run.finishCall(id)
                val action = item.obj("action")
                sink.emit(ChatEvent.ToolInputAvailable(
                    id, "web_search", action?.toString() ?: "{}", title = "Web search",
                    source = "OpenAI", category = ToolCategory.SEARCH,
                ))
                if (item.str("status") == "completed") {
                    sink.emit(ChatEvent.ToolOutput(id, action?.str("query") ?: action?.str("url") ?: "Search completed"))
                } else {
                    sink.emit(ChatEvent.ToolError(id, "Provider search did not complete."))
                }
            }
            "message" -> {
                (item["content"] as? JsonArray)?.forEachIndexed { index, value ->
                    val part = value as? JsonObject ?: return@forEachIndexed
                    if (part.str("type") != "output_text") return@forEachIndexed
                    val partId = textId(id, index)
                    if (partId !in text && !part.str("text").isNullOrEmpty()) {
                        val body = part.str("text").orEmpty()
                        delta(partId, body)
                        sink.emit(ChatEvent.TextDelta(partId, body))
                        sink.emit(ChatEvent.TextEnd(partId))
                    }
                    (part["annotations"] as? JsonArray)?.filterIsInstance<JsonObject>()?.forEach { citation(partId, it) }
                }
            }
        }
    }

    suspend fun complete() {
        if (started != finished) throw ChatBackendException("Incomplete web search stream.")
        for ((id, refs) in annotations) run.annotate(sink, id, text[id]?.toString().orEmpty(), refs)
        run.settle()
    }
}

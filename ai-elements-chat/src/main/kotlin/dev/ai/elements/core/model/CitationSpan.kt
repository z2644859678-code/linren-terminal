package dev.ai.elements.core.model

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.encodeToJsonElement
import kotlinx.serialization.json.decodeFromJsonElement

/**
 * A reference in one [TextPart]. Offsets are UTF-16, with an exclusive end. The URL joins to
 * [SourcePart.url] even when a reducer deduplicates links reported by several tools.
 * Keep original answer text intact. These annotations are for local rendering and persistence.
 */
@Serializable
class CitationSpan(val textId: String, val start: Int, val endExclusive: Int, val url: String) {
    companion object {
        const val METADATA_KEY: String = "dev.ai.elements.citationSpans"

        /** Complete snapshot for ChatEvent.Metadata. Never send this local mapping as a wire format. */
        fun metadata(spans: List<CitationSpan>): JsonObject =
            JsonObject(mapOf(METADATA_KEY to Json.encodeToJsonElement(spans)))
    }
}

/** Old messages and foreign metadata continue to work without local annotations. */
val Message.citationSpans: List<CitationSpan>
    get() {
        val value = metadata?.get(CitationSpan.METADATA_KEY) ?: return emptyList()
        return runCatching { Json.decodeFromJsonElement<List<CitationSpan>>(value) }.getOrDefault(emptyList())
    }

package dev.ai.elements.core.model

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.decodeFromJsonElement
import kotlinx.serialization.json.encodeToJsonElement

/**
 * Local provenance for one [SourcePart]. Dates retain the supplied precision and zone, if any.
 * [estimatedAt] may indicate publication OR modification. [cited] requires explicit evidence
 * in the original answer, including when a report retains only a shortened summary.
 */
@Serializable
class SourceDetails(
    val url: String,
    val providerId: String? = null,
    val publishedAt: String? = null,
    val updatedAt: String? = null,
    val retrievedAt: String? = null,
    val estimatedAt: String? = null,
    val cited: Boolean = false,
) {
    companion object {
        const val METADATA_KEY: String = "dev.ai.elements.sourceDetails"

        /** Local message metadata only. The reducer merges successive tool calls by URL. */
        fun metadata(details: List<SourceDetails>): JsonObject =
            JsonObject(mapOf(METADATA_KEY to JsonObject(details.associate { it.url to Json.encodeToJsonElement(it) })))
    }
}

/** Candidates in source order. A URL in tool output or an unverified numeric marker is not a citation. */
val Message.sourceDetails: List<SourceDetails>
    get() {
        val entries = metadata?.get(SourceDetails.METADATA_KEY) as? JsonObject
        val texts = parts.filterIsInstance<TextPart>().associate { it.id to it.text }
        val cited = citationSpans.filter { span ->
            val text = texts[span.textId] ?: return@filter false
            span.start >= 0 && span.endExclusive > span.start && span.endExclusive <= text.length
        }.mapTo(mutableSetOf()) { it.url }
        return parts.filterIsInstance<SourcePart>().distinctBy { it.url }.map { source ->
            val entry = entries?.get(source.url)?.let {
                runCatching { Json.decodeFromJsonElement<SourceDetails>(it) }.getOrNull()
            }?.takeIf { it.url == source.url }
            SourceDetails(
                source.url, entry?.providerId, entry?.publishedAt, entry?.updatedAt, entry?.retrievedAt,
                entry?.estimatedAt, entry?.cited == true || source.url in cited,
            )
        }
    }

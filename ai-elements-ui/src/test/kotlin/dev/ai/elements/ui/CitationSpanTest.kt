package dev.ai.elements.ui

import dev.ai.elements.core.model.CitationSpan
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.SourcePart
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.ui.chat.citedText
import org.junit.Assert.assertEquals
import org.junit.Test

class CitationSpanTest {
    private val link = "https://example.org/"
    private val sources = listOf(SourcePart("s", link, "Example"))

    @Test fun displayOnlyCitationsIgnoreWrongPartBadOffsetsAndDuplicates() {
        val part = TextPart("a", "😀资料 here")
        val message = Message("id", Role.ASSISTANT, listOf(part) + sources, metadata = CitationSpan.metadata(listOf(
            CitationSpan("a", 2, 4, link), CitationSpan("a", 2, 4, link), CitationSpan("a", 0, 1, link),
            CitationSpan("b", 0, 2, link), CitationSpan("a", 0, 80, link), CitationSpan("a", 3, 5, "https://other.example/"),
        )))
        assertEquals("😀资料 [1] here", message.citedText(part, sources))
        assertEquals("😀资料 here", message.text)
        assertEquals(part.text, message.copy(metadata = null).citedText(part, sources))
    }

    @Test fun existingMarkdownLinkIsNotRepeated() {
        val part = TextPart("m", "([Example]($link))")
        val message = Message("id", Role.ASSISTANT, listOf(part) + sources,
            metadata = CitationSpan.metadata(listOf(CitationSpan("m", 0, part.text.length, link))))
        assertEquals(part.text, message.citedText(part, sources))
    }
}

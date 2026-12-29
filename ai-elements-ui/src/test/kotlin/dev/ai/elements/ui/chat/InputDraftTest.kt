package dev.ai.elements.ui.chat

import dev.ai.elements.core.chat.InputRequest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.*
import org.junit.Test

class InputDraftTest {
    @Test fun twoOwnersWithIdenticalRequestsNeverShareInputOrRetryState() {
        val request = InputRequest("same", "Title?", Json.parseToJsonElement(
            """{"type":"object","properties":{"title":{"type":"string","default":"initial"}}}"""
        ).jsonObject)
        val first = InputDraft(request)
        val second = InputDraft(request)
        val field = requireNotNull(first.form).values
        field["title"] = "unsent"
        first.sent = true
        assertFalse(second.sent)
        assertEquals("initial", requireNotNull(second.form).values["title"])
        second.sent = true
        first.allowRetry()
        assertTrue(second.sent)
        assertFalse(first.sent)
        assertEquals("unsent", field["title"])
        assertEquals("initial", requireNotNull(InputDraft(request).form).values["title"])
    }
}

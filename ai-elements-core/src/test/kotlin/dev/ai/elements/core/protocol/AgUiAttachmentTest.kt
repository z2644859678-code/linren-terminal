package dev.ai.elements.core.protocol

import dev.ai.elements.core.model.FilePart
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.protocol.agui.toAgUi
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Test

class AgUiAttachmentTest {
    @Test
    fun multimodalUserMessageMatchesOfficialSdk() {
        val fixture = checkNotNull(javaClass.getResourceAsStream("/fixtures/agui/user-attachments.json"))
            .bufferedReader().use { Json.parseToJsonElement(it.readText()) }
        val message = Message(
            "mixed-user",
            Role.USER,
            listOf(
                TextPart("text", "Review these files"),
                FilePart("image", "image/png", "https://example.com/image.png"),
                FilePart("document", "application/pdf", "data:application/pdf;base64,c2FtcGxl"),
                FilePart("local", "application/pdf", "content://local/example"),
                FilePart("audio", "audio/ogg", "https://example.com/audio.ogg"),
                FilePart("video", "video/mp4", "https://example.com/video.mp4"),
            ),
        )
        assertEquals(fixture, message.toAgUi().single())
    }

    @Test
    fun plainTextRetainsTheScalarContent() {
        val message = Message("text-user", Role.USER, listOf(TextPart("text", "Hello")))
        assertEquals("Hello", message.toAgUi().single()["content"]?.jsonPrimitive?.content)
    }
}

package dev.ai.elements.core.protocol

import dev.ai.elements.core.chat.ChatEvent
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.protocol.aisdk.UiMessageStreamBackend
import java.io.IOException
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.filterIsInstance
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assume.assumeNotNull
import org.junit.Test

class WebSocketChatTest {
    private fun history(text: String) = listOf(Message("u", Role.USER, listOf(TextPart("t", text))))

    @Test fun recordedOfficialChunksProduceText() {
        val lines = requireNotNull(javaClass.getResource("/fixtures/aisdk/websocket-v7.jsonl")).readText().lines()
        val events = lines.drop(1).filter(String::isNotBlank).flatMap {
            UiMessageStreamBackend.parseChunks(Json.parseToJsonElement(it).jsonObject)
        }
        assertEquals(listOf("Hello"), events.filterIsInstance<ChatEvent.TextDelta>().map { it.delta })
    }

    @Test fun liveOfficialPeerAndDisconnect() {
        val endpoint = System.getenv("AI_ELEMENTS_TEST_WS")
        assumeNotNull(endpoint)
        val backend = UiMessageStreamBackend(requireNotNull(endpoint))
        val events = runBlocking { backend.stream(history("hello")).toList() }
        assertEquals(listOf("Hello"), events.filterIsInstance<ChatEvent.TextDelta>().map { it.delta })
        assertEquals(ChatEvent.Finish, events.last())
        val cancelled = runBlocking { backend.stream(history("await-abort")).filterIsInstance<ChatEvent.TextDelta>().first().delta }
        val acknowledgement = runBlocking { backend.stream(history("was-aborted:$cancelled")).toList() }
        assertEquals("true", acknowledgement.filterIsInstance<ChatEvent.TextDelta>().single().delta)
        val replay = runBlocking { backend.resume("retained").toList() }
        assertEquals(listOf("retained"), replay.filterIsInstance<ChatEvent.TextDelta>().map { it.delta })
        assertEquals(listOf(ChatEvent.Finish), runBlocking { backend.resume("missing").toList() })
        assertThrows(IOException::class.java) { runBlocking { backend.stream(history("gap")).toList() } }
        assertThrows(IOException::class.java) { runBlocking { backend.stream(history("disconnect")).toList() } }
    }
}

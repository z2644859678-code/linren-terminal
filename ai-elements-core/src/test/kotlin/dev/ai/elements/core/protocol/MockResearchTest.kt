package dev.ai.elements.core.protocol

import dev.ai.elements.core.agent.AgentTool
import dev.ai.elements.core.agent.ToolCallContext
import dev.ai.elements.core.chat.ChatEvent
import dev.ai.elements.core.chat.ToolApprover
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.model.ToolCategory
import dev.ai.elements.core.provider.mock.MockAgentBackend
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.*
import org.junit.Test

class MockResearchTest {
    @Test fun responseUsesOnlyRetrievedSourcesEvenWhenRejectedOrEmpty() = runTest {
        var calls = 0
        val tool = object : AgentTool {
            override val name = "lookup"
            override val description = "Lookup"
            override val parameters = JsonObject(emptyMap())
            override val requiresApproval = true
            override fun categoryFor(arguments: JsonObject) = ToolCategory.SEARCH
            override suspend fun execute(arguments: JsonObject): String {
                if (++calls == 1) ToolCallContext.current()?.source("https://example.org/", "Actual source")
                return "result $calls"
            }
        }
        suspend fun run(allow: Boolean) =
            MockAgentBackend(listOf(tool), ToolApprover { allow }, 0)
                .stream(listOf(Message("u", Role.USER, listOf(TextPart("t", "lookup {}"))))).toList()
        assertTrue(run(false).none { it is ChatEvent.SourceUrl })
        assertEquals(0, calls)
        val result = run(true)
        assertEquals("https://example.org/", result.filterIsInstance<ChatEvent.SourceUrl>().single().url)
        val answer = result.filterIsInstance<ChatEvent.TextDelta>().joinToString("") { it.delta }
        assertTrue(answer.contains("result 1"))
        assertFalse(answer.contains("Mermaid"))
        assertTrue(run(true).none { it is ChatEvent.SourceUrl })
    }
}

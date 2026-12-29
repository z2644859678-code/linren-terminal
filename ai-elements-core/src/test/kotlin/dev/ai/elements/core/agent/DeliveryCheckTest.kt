package dev.ai.elements.core.agent

import dev.ai.elements.core.chat.ChatBackend
import dev.ai.elements.core.chat.ChatEvent
import dev.ai.elements.core.chat.InputRequest
import dev.ai.elements.core.chat.InputResponse
import dev.ai.elements.core.chat.ToolApprover
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.provider.ModelRequestObserver
import dev.ai.elements.core.provider.modelStep
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.*
import org.junit.Test

class DeliveryCheckTest {
    private fun backend(
        approver: ToolApprover = ToolApprover { false },
        action: suspend ToolCallContext.() -> Unit,
    ): ChatBackend {
        val tool = object : AgentTool {
            override val name = "read"
            override val description = name
            override val parameters = JsonObject(emptyMap())
            override suspend fun execute(arguments: JsonObject): String {
                requireNotNull(ToolCallContext.current()).action()
                return "private"
            }
        }
        return ChatBackend { flow { runTool(listOf(tool), approver, "call", "read", "{}") } }
    }

    @Test fun eachUpdateChecksTheOriginalGrantBeforeDelivery() = runBlocking<Unit> {
        val reports = listOf<suspend ToolCallContext.() -> Unit>(
            { progress("private") },
            { source("https://example.org", "private") },
            { data("id", "result", JsonPrimitive("private")) },
            { file("text/plain", "private") },
            { content("image/png", "private") },
            { subagent(Message("sub", Role.ASSISTANT, listOf(TextPart("t", "private")))) },
            { error("private") },
            {},
        )
        for (report in reports) for (revoke in listOf(false, true)) {
            val events = mutableListOf<ChatEvent>()
            var allowed = true
            var observed = 0
            val model = backend { allowed = !revoke; report() }
                .withDeliveryCheck { true }.withDeliveryCheck { allowed }
            val result = runCatching {
                model.stream(emptyList()).flowOn(ToolResultObserver { _, _, _, _ -> observed++ }).toList(events)
            }
            assertEquals(revoke, result.exceptionOrNull() is CancellationException)
            assertEquals(!revoke, "private" in events.toString())
            assertEquals(if (revoke) 0 else 1, observed)
        }
    }

    @Test fun failedCheckAndRevocationWhileWaitingForInputAreClosed() = runBlocking<Unit> {
        var permitted = true
        var writes = 0
        val answers = object : ToolApprover {
            override suspend fun approve(toolCallId: String) = false
            override suspend fun input(request: InputRequest): InputResponse {
                permitted = false
                return InputResponse.Accept()
            }
        }
        val model = backend(answers) {
            approver.input(InputRequest("q", "Continue?"))
            writes++
        }.withDeliveryCheck { if (!permitted) error("private-store") else true }
        repeat(2) {
            val failure = runCatching { model.stream(emptyList()).toList() }.exceptionOrNull()
            assertTrue(failure is CancellationException)
            assertFalse(failure.toString().contains("private-store"))
        }
        assertEquals(0, writes)
    }

    @Test fun revokeDuringReservationBlocksRequestAtProducer() = runBlocking<Unit> {
        var allowed = true
        var sends = 0
        val observer = ModelRequestObserver {
            allowed = false
            val finish: suspend (Long, Long) -> Unit = { _, _ -> error("unreachable") }
            finish
        }
        val model = ChatBackend { flow { modelStep("test") { sends++ } } }.withDeliveryCheck { allowed }
        val failure = runCatching { model.stream(emptyList()).flowOn(observer).toList() }.exceptionOrNull()
        assertTrue(failure is CancellationException)
        assertEquals(0, sends)
    }
}

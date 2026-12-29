package dev.ai.elements.core.agent

import dev.ai.elements.core.chat.ChatBackend
import dev.ai.elements.core.chat.InputRequest
import dev.ai.elements.core.chat.ToolApprover
import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn

/**
 * Narrow an already bound backend for one collection. Capture the original grant version.
 * [stillAuthorized] must be synchronous, thread-safe and side-effect free. False or check
 * failure stops the flow via cancellation. Nested checks intersect with their parents.
 *
 * Checks access on collection and before forwarding events. The built-in model and tool loops
 * also check on the producer side. Custom transports, host writes, downstream buffers and
 * already dispatched work need their own checks. This does not bind data or grant authority.
 */
fun ChatBackend.withDeliveryCheck(stillAuthorized: () -> Boolean): ChatBackend = ChatBackend { history ->
    flow {
        val gate = DeliveryCheck(currentCoroutineContext()[DeliveryCheck], stillAuthorized)
        gate.verify()
        this@withDeliveryCheck.stream(history).flowOn(gate).catch { failure ->
            if (failure is Exception && failure !is CancellationException) gate.verify()
            throw failure
        }.collect { event ->
            gate.verify()
            emit(event)
        }
        gate.verify()
    }
}

internal class DeliveryCheck(
    private val parent: DeliveryCheck?,
    private val allowed: () -> Boolean,
) : AbstractCoroutineContextElement(Key) {
    companion object Key : CoroutineContext.Key<DeliveryCheck>

    fun guard(delegate: ToolApprover) = object : ToolApprover {
        override suspend fun approve(toolCallId: String) = checked { delegate.approve(toolCallId) }
        override suspend fun decide(toolCallId: String) = checked { delegate.decide(toolCallId) }
        override suspend fun input(request: InputRequest) = checked { delegate.input(request) }
    }

    private suspend fun <T> checked(action: suspend () -> T): T {
        verify()
        return action().also { verify() }
    }

    fun verify() {
        parent?.verify()
        val valid = try {
            allowed()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            false
        }
        if (!valid) throw CancellationException("Delivery authorization changed.")
    }
}

internal suspend fun verifyDelivery() = currentCoroutineContext()[DeliveryCheck]?.verify()

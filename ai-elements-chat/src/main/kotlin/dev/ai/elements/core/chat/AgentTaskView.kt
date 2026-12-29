package dev.ai.elements.core.chat

import dev.ai.elements.core.model.Message
import kotlinx.serialization.Serializable
import kotlinx.serialization.Transient

/** A task can have several attempts. A decision belongs to one attempt only. */
@Serializable
enum class AgentTaskStatus {
    QUEUED, RUNNING, WAITING_APPROVAL, WAITING_INPUT, COMPLETED, FAILED, CANCELLED, INTERRUPTED;

    val needsAttention: Boolean get() = this == WAITING_APPROVAL || this == WAITING_INPUT
    val isActive: Boolean get() = this == QUEUED || this == RUNNING || needsAttention
}

/** Protocol-independent, displayable task state. A host may project this from any executor.
 * Use both identifiers when responding to a pending decision. No storage or routing key is needed.
 */
@Serializable
data class AgentTaskView(
    val id: String,
    val conversationId: String,
    val runId: String,
    val goal: String,
    val createdAt: Long,
    val status: AgentTaskStatus = AgentTaskStatus.QUEUED,
    val messages: List<Message> = emptyList(),
    val followUps: List<String> = emptyList(),
    val error: String? = null,
    val unread: Boolean = false,
    @Transient val approvalId: String? = null,
    @Transient val input: InputRequest? = null,
    val finishedAt: Long? = null,
) {
    val needsAttention: Boolean get() = status.needsAttention

    val isActive: Boolean get() = status.isActive
}

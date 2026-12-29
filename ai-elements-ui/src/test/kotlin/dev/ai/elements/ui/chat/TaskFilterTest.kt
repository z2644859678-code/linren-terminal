package dev.ai.elements.ui.chat

import dev.ai.elements.core.chat.AgentTaskView
import dev.ai.elements.core.chat.AgentTaskStatus
import org.junit.Assert.assertEquals
import org.junit.Test

class TaskFilterTest {
    @Test fun pendingRequestsStayInTheInboxAndReadResultsLeaveIt() {
        val tasks = AgentTaskStatus.entries.map { status ->
            AgentTaskView(status.name, "chat", "run", "goal", 0, status)
        }
        val attention = listOf(AgentTaskStatus.WAITING_APPROVAL, AgentTaskStatus.WAITING_INPUT)
        assertEquals(tasks, tasks.filter(TaskFilter.ALL::includes))
        assertEquals(
            listOf(AgentTaskStatus.QUEUED, AgentTaskStatus.RUNNING) + attention,
            tasks.filter(TaskFilter.ACTIVE::includes).map { it.status },
        )
        assertEquals(attention, tasks.filter(TaskFilter.INBOX::includes).map { it.status })
        val results = tasks.filterNot { it.isActive }.map { it.copy(unread = true) }
        assertEquals(results, results.filter(TaskFilter.INBOX::includes))
    }
}

package dev.ai.elements.ui.chat

import dev.ai.elements.core.chat.AgentTaskStatus
import dev.ai.elements.core.model.ToolState
import org.junit.Assert.*
import org.junit.Test

class AgentTimelineTest {
    @Test fun unfinishedToolsAndApprovalsNeverBecomeSuccessfulByEndingTheRun() {
        for (step in listOf(
            AgentTimelineStep("a", "A", ToolState.APPROVAL_REQUESTED),
            AgentTimelineStep("b", "B", ToolState.INPUT_STREAMING),
            AgentTimelineStep("c", "C", ToolState.OUTPUT_AVAILABLE, preliminary = true),
        )) {
            assertEquals(AgentTaskStatus.INTERRUPTED, step.displayStatus(AgentTaskStatus.COMPLETED))
            assertEquals(AgentTaskStatus.INTERRUPTED, step.displayStatus(AgentTaskStatus.INTERRUPTED))
        }
        val call = AgentTimelineStep("d", "D", ToolState.APPROVAL_REQUESTED)
        assertEquals(AgentTaskStatus.WAITING_APPROVAL, call.displayStatus(AgentTaskStatus.WAITING_APPROVAL))
        assertEquals(AgentTaskStatus.COMPLETED, call.copy(state = ToolState.OUTPUT_AVAILABLE).displayStatus(AgentTaskStatus.FAILED))
        assertEquals(AgentTaskStatus.FAILED, call.copy(state = ToolState.OUTPUT_ERROR).displayStatus(AgentTaskStatus.COMPLETED))
        assertEquals(AgentTaskStatus.CANCELLED, call.copy(state = ToolState.OUTPUT_DENIED).displayStatus(AgentTaskStatus.COMPLETED))
    }
}

package dev.ai.elements.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.requiredWidth
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role as UiRole
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertHasClickAction
import androidx.compose.ui.test.assertHeightIsAtLeast
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import dev.ai.elements.core.chat.AgentTaskView
import dev.ai.elements.core.chat.AgentTaskStatus
import dev.ai.elements.core.chat.ChatBackend
import dev.ai.elements.core.chat.InputRequest
import dev.ai.elements.core.chat.InputResponse
import dev.ai.elements.core.chat.ToolDecision
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.SourcePart
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.ui.chat.AgentReport
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.ToolPart
import dev.ai.elements.core.model.ToolState
import dev.ai.elements.ui.chat.AgentInbox
import dev.ai.elements.ui.chat.AgentTaskBar
import dev.ai.elements.ui.chat.AgentTaskCard
import dev.ai.elements.ui.chat.AgentTaskDetail
import dev.ai.elements.ui.chat.AgentTaskList
import dev.ai.elements.ui.chat.PersonalAgentChat
import dev.ai.elements.ui.chat.rememberChat
import dev.ai.elements.ui.theme.AiElementsTheme
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.flow.emptyFlow
import org.junit.Assert.assertTrue
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class AgentTasksTest {
    @get:Rule val compose = createComposeRule()

    private val task = AgentTaskView("first", "chat", "run", "Prepare notes", 1)

    @Test fun completedReportUsesNeutralSourcePartsAndKeepsItsOwnAction() {
        var opened = 0
        val answer = Message("r", Role.ASSISTANT, listOf(
            TextPart("t", "Findings"),
            SourcePart("one", "https://example.org/guide", "Guide"),
            SourcePart("two", "https://example.org/guide", "Repeated source"),
        ))
        val result = task.copy(status = AgentTaskStatus.COMPLETED, messages = listOf(answer))
        compose.setContent {
            AiElementsTheme { AgentReport(result, onOpen = { opened++ }) }
        }
        compose.onNodeWithTag("agent-task-first").assertHasClickAction()
        compose.onNodeWithTag("inline-citation").assertIsDisplayed().performClick()
        compose.onNodeWithTag("citation-source").assertIsDisplayed()
        assertEquals(0, opened)
    }

    @Test fun taskTargetsRemainLabelledButtonsWithEnlargedTextInANarrowPane() {
        val waiting = task.copy(status = AgentTaskStatus.WAITING_INPUT, input = InputRequest("q", "Which date?"))
        compose.setContent {
            AiElementsTheme {
                CompositionLocalProvider(LocalDensity provides Density(LocalDensity.current.density, fontScale = 1.6f)) {
                    Column(Modifier.requiredWidth(240.dp)) {
                        AgentTaskBar(listOf(waiting), onOpen = {})
                        AgentTaskCard(waiting, onOpen = {})
                    }
                }
            }
        }
        for (tag in listOf("agent-task-bar", "agent-task-first")) {
            compose.onNodeWithTag(tag).assertHasClickAction().assertHeightIsAtLeast(48.dp)
                .assert(SemanticsMatcher.expectValue(SemanticsProperties.Role, UiRole.Button))
        }
        compose.onNodeWithTag("agent-task-first").assertTextContains(waiting.goal)
    }

    @Test fun personalChatRetainsEditsDuringDispatchAndOpensTheUnreadReport() {
        val submitted = CompletableDeferred<String>()
        val accepted = CompletableDeferred<Boolean>()
        val report = task.copy(status = AgentTaskStatus.COMPLETED, unread = true)
        val prompts = mutableListOf<String>()
        var opened: AgentTaskView? = null
        compose.setContent {
            AiElementsTheme {
                PersonalAgentChat(
                    controller = rememberChat { ChatBackend { emptyFlow() } },
                    tasks = listOf(report),
                    onDelegate = { prompts += it; submitted.complete(it); accepted.await() },
                    onOpenTasks = {},
                    onOpenTask = { opened = it },
                )
            }
        }
        compose.onNodeWithTag("agent-task-first").performClick()
        compose.onNodeWithTag("prompt-input").performTextReplacement("Make a list")
        // Text replacement can move the IME and button between pointer down and up.
        // Exercise the button action, then synchronize with the suspended host callback.
        compose.onNodeWithTag("prompt-input").assertTextContains("Make a list")
        val delegate = compose.onNodeWithTag("delegate-task").assertIsDisplayed().assertIsEnabled()
        delegate.performSemanticsAction(SemanticsActions.OnClick) { assertTrue(it()) }
        compose.waitUntil(10_000) { submitted.isCompleted }
        delegate.assertIsNotEnabled()
        compose.onNodeWithTag("send-button").assertIsNotEnabled()
        compose.onNodeWithTag("prompt-input").performTextReplacement("Keep this edit")
        compose.onNodeWithTag("send-button").assertIsEnabled()
        compose.runOnIdle {
            assertEquals(report, opened)
            assertEquals(listOf("Make a list"), prompts)
            accepted.complete(true)
        }
        compose.onNodeWithTag("prompt-input").assertTextContains("Keep this edit")
    }

    @Test fun standaloneInboxHidesReadReports() {
        var report by mutableStateOf(task.copy(status = AgentTaskStatus.COMPLETED, unread = true))
        compose.setContent {
            AiElementsTheme {
                AgentInbox(listOf(report), onOpen = { report = it.copy(unread = false) })
            }
        }
        compose.onNodeWithTag("agent-task-first").performClick()
        compose.onNodeWithTag("agent-task-first").assertDoesNotExist()
    }

    @Test fun inboxRetainsOpenRequestsAndSelectsTheCorrectTask() {
        val completed = task.copy(id = "second", status = AgentTaskStatus.COMPLETED, unread = true)
        val pending = task.copy(id = "third", status = AgentTaskStatus.WAITING_INPUT, input = InputRequest("who", "Who?"))
        var selected: AgentTaskView? = null
        compose.setContent {
            AiElementsTheme {
                AgentTaskList(listOf(task, completed, pending), onOpen = { selected = it })
            }
        }
        compose.onNodeWithTag("agent-filter-inbox").performClick().assertIsSelected()
        compose.onNodeWithTag("agent-task-first").assertDoesNotExist()
        compose.onNodeWithTag("agent-task-second").performClick()
        compose.runOnIdle { assertEquals(completed, selected) }
        compose.onNodeWithTag("agent-task-third").performClick()
        compose.runOnIdle { assertEquals(pending, selected) }
        compose.onNodeWithTag("agent-filter-active").performClick().assertIsSelected()
        compose.onNodeWithTag("agent-task-first").assertIsDisplayed()
        compose.onNodeWithTag("agent-task-second").assertDoesNotExist()
    }

    @Test fun detailScopesApprovalToOneRunAndResetsRepeatedQuestionIds() {
        var current by mutableStateOf(
            task.copy(
                status = AgentTaskStatus.WAITING_APPROVAL, approvalId = "call",
                messages = listOf(Message("response", Role.ASSISTANT, listOf(ToolPart("call", "save", ToolState.APPROVAL_REQUESTED)))),
            ),
        )
        val decisions = mutableListOf<Pair<String, ToolDecision>>()
        val answers = mutableListOf<Pair<String, InputResponse>>()
        compose.setContent {
            AiElementsTheme {
                val displayed = current
                AgentTaskDetail(
                    displayed,
                    onToolDecision = { id, decision -> decisions.add(id to decision) },
                    onInputResponse = { _, value -> answers.add(displayed.runId to value) },
                )
            }
        }
        compose.onNodeWithTag("approval-more").assertDoesNotExist()
        compose.onNodeWithTag("approve").performClick()
        compose.runOnIdle {
            assertEquals(listOf("call" to ToolDecision(true)), decisions)
            current = current.copy(approvalId = null, status = AgentTaskStatus.CANCELLED)
        }
        compose.onNodeWithTag("approve").assertDoesNotExist()
        for (run in listOf("a", "b")) {
            compose.runOnIdle {
                current = task.copy(runId = run, status = AgentTaskStatus.WAITING_INPUT, input = InputRequest("same", "Continue?"))
            }
            compose.onNodeWithTag("input-decline").performClick()
        }
        compose.runOnIdle { assertEquals(listOf("a" to InputResponse.Decline, "b" to InputResponse.Decline), answers) }
    }
}

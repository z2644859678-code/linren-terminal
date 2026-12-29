package dev.ai.elements.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.requiredWidth
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertHasClickAction
import androidx.compose.ui.test.assertHeightIsAtLeast
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import dev.ai.elements.core.chat.AgentTaskStatus
import dev.ai.elements.core.chat.AgentTaskView
import dev.ai.elements.ui.chat.AgentTrace
import dev.ai.elements.ui.chat.AgentWorkQueue
import dev.ai.elements.ui.chat.TraceStep
import dev.ai.elements.ui.icons.AiIcons
import dev.ai.elements.ui.theme.AiElementStyles
import dev.ai.elements.ui.theme.AiElementsTheme
import dev.ai.elements.ui.theme.ProvideAiElementStyle
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class AgentWorkTest {
    @get:Rule val compose = createComposeRule()

    private fun label(id: Int) = InstrumentationRegistry.getInstrumentation().targetContext.getString(id)

    @Test fun queueMovesFinishedItemsAndOpensTheDisplayedRun() {
        var task by mutableStateOf(AgentTaskView("draft", "chat-a", "first", "Draft a summary", 1))
        val other = task.copy(id = "check", conversationId = "chat-b", runId = "other", status = AgentTaskStatus.FAILED)
        var opened: AgentTaskView? = null
        compose.setContent {
            AiElementsTheme {
                AgentWorkQueue(listOf(task, other), onOpen = { opened = it }, sourceLabel = { it.conversationId })
            }
        }
        compose.onNodeWithTag("work-item-check").assertTextContains(label(R.string.ai_task_failed))
            .assertTextContains("chat-b").performClick()
        compose.runOnIdle { assertEquals(other, opened) }
        compose.onNodeWithTag("work-finished").performClick()
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, label(R.string.ai_collapsed)))
        compose.onNodeWithTag("work-item-check").assertDoesNotExist()
        compose.onNodeWithTag("work-item-draft").assertTextContains(label(R.string.ai_task_queued))
        compose.runOnIdle { task = task.copy(status = AgentTaskStatus.COMPLETED) }
        compose.onNodeWithTag("work-open").assertDoesNotExist()
        compose.onNodeWithTag("work-item-draft").assertDoesNotExist()
        compose.onNodeWithTag("work-finished").performClick()
        compose.onNodeWithTag("work-item-draft").assertTextContains(label(R.string.ai_step_done)).performClick()
        compose.runOnIdle { assertEquals(task, opened) }
        compose.runOnIdle { task = task.copy(runId = "next", status = AgentTaskStatus.WAITING_APPROVAL) }
        compose.onNodeWithTag("work-item-draft").assertTextContains(label(R.string.ai_task_needs_approval)).performClick()
        compose.runOnIdle { assertEquals("next", opened?.runId) }
    }

    @Test fun narrowQueueRetainsOutcomeLabelsAndAccessibleActions() {
        val task = AgentTaskView("stop", "chat", "r1", "Review launch notes", 1, AgentTaskStatus.CANCELLED)
        val second = task.copy(id = "lost", goal = "Upload change list", status = AgentTaskStatus.INTERRUPTED)
        compose.setContent {
            CompositionLocalProvider(LocalDensity provides Density(LocalDensity.current.density, 1.6f)) {
                AiElementsTheme {
                    ProvideAiElementStyle(AiElementStyles.bloom()) {
                        AgentWorkQueue(listOf(task, second), onOpen = {}, modifier = Modifier.requiredWidth(224.dp))
                    }
                }
            }
        }
        compose.onNodeWithTag("work-item-stop").assertTextContains(label(R.string.ai_task_cancelled))
        compose.onNodeWithTag("work-item-lost").assertTextContains(label(R.string.ai_task_interrupted))
        for (tag in listOf("work-finished", "work-item-stop", "work-item-lost")) {
            compose.onNodeWithTag(tag).assertHasClickAction().assertHeightIsAtLeast(48.dp)
                .assert(SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Button))
        }
    }

    @Test fun traceDetailsFollowStepIdentityAndActionsStayIndependent() {
        var ordered by mutableStateOf(listOf("Research", "Publish"))
        var opened: String? = null
        compose.setContent {
            AiElementsTheme {
                ProvideAiElementStyle(AiElementStyles.ink()) {
                    Box(Modifier.requiredWidth(236.dp)) {
                        AgentTrace {
                            for (name in ordered) key(name) {
                                TraceStep(
                                    title = name, status = AgentTaskStatus.COMPLETED, description = "Summary of $name",
                                    leading = { Icon(AiIcons.Description, "File for $name") },
                                    action = { TextButton(onClick = { opened = name }) { Text("Open $name") } },
                                ) { Text("Details for $name") }
                            }
                            TraceStep("Send", AgentTaskStatus.QUEUED)
                        }
                    }
                }
            }
        }
        compose.onNodeWithContentDescription("File for Research", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithText("Research").assertHasClickAction().performClick()
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, label(R.string.ai_expanded)))
        compose.onNodeWithText("Details for Research").assertIsDisplayed()
        compose.onNodeWithText("Details for Publish").assertDoesNotExist()
        compose.onNodeWithText("Open Research").performClick()
        compose.runOnIdle {
            assertEquals("Research", opened)
            ordered = ordered.reversed()
        }
        compose.onNodeWithText("Details for Research").assertIsDisplayed()
        compose.onNodeWithText("Details for Publish").assertDoesNotExist()
        compose.onNodeWithText("Research").performClick()
        compose.onNodeWithText("Details for Research").assertDoesNotExist()
        compose.onNodeWithText("Send").assertExists()
    }
}

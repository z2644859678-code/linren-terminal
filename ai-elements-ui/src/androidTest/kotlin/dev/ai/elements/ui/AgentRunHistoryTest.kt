package dev.ai.elements.ui

import android.graphics.Bitmap
import android.util.Base64
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.ExperimentalTestApi
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.test.ext.junit.runners.AndroidJUnit4
import dev.ai.elements.core.chat.AgentTaskStatus
import dev.ai.elements.core.chat.AgentTaskView
import dev.ai.elements.core.model.DataPart
import dev.ai.elements.core.model.FilePart
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.ReasoningPart
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.model.ToolPart
import dev.ai.elements.core.model.ToolState
import dev.ai.elements.ui.chat.AgentRunHistory
import dev.ai.elements.ui.chat.AgentRunProgress
import androidx.compose.runtime.mutableStateOf
import dev.ai.elements.ui.chat.FileLoader
import dev.ai.elements.ui.chat.LocalFileLoader
import dev.ai.elements.ui.chat.LocalToolDecision
import dev.ai.elements.ui.theme.AiElementsTheme
import java.io.ByteArrayOutputStream
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@OptIn(ExperimentalTestApi::class)
@RunWith(AndroidJUnit4::class)
class AgentRunHistoryTest {
    @get:Rule val compose = createComposeRule()

    private val base = AgentTaskView("task", "chat", "run", "Review", 1, status = AgentTaskStatus.COMPLETED)

    @Test fun archiveIsPassiveEvenWhenTheParentProvidesActionsAndFileLoading() {
        var loaded = 0
        var decisions = 0
        val child = Message("child", Role.ASSISTANT, listOf(
            ToolPart("inner", "edit", ToolState.APPROVAL_REQUESTED, """{"value":1}"""),
        ))
        val reply = Message("reply", Role.ASSISTANT, listOf(
            ToolPart("call", "lookup", ToolState.OUTPUT_AVAILABLE, "{}", "original result", subagent = child),
            FilePart("remote", "image/png", "https://example.org/never-fetch.png", "remote.png"),
            ReasoningPart("thought", "private reasoning"),
            DataPart("app", "interactive", JsonPrimitive("private data")),
            TextPart("text", "saved answer"),
        ))
        compose.setContent {
            AiElementsTheme {
                CompositionLocalProvider(
                    LocalFileLoader provides FileLoader { loaded++; null },
                    LocalToolDecision provides { _, _ -> decisions++ },
                ) { AgentRunHistory(base.copy(messages = listOf(reply))) }
            }
        }
        compose.onNodeWithTag("tool-lookup").performClick()
        compose.onNodeWithText("original result", substring = true, useUnmergedTree = true).assertExists()
        compose.onNodeWithTag("tool-lookup").performClick()
        compose.onNodeWithTag("agent-run-history").performScrollToNode(hasTestTag("tool-edit"))
        compose.onNodeWithTag("tool-edit").performClick()
        compose.onNodeWithTag("approve", useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithTag("deny", useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithTag("agent-run-history").performScrollToNode(hasTestTag("run-file-2"))
        compose.onNodeWithText("remote.png").assertExists()
        compose.onNodeWithText("private reasoning").assertDoesNotExist()
        compose.onNodeWithText("private data").assertDoesNotExist()
        compose.runOnIdle {
            assertEquals(0, loaded)
            assertEquals(0, decisions)
        }
    }

    @Test fun savedScreenshotOpensLocallyWithoutCallingTheFileLoader() {
        val png = ByteArrayOutputStream()
        val bitmap = Bitmap.createBitmap(8, 8, Bitmap.Config.ARGB_8888)
        bitmap.compress(Bitmap.CompressFormat.PNG, 100, png)
        bitmap.recycle()
        var loads = 0
        val image = FilePart("saved", "image/png",
            "data:image/png;base64," + Base64.encodeToString(png.toByteArray(), Base64.NO_WRAP))
        val reply = Message("m", Role.ASSISTANT, listOf(image))
        compose.setContent {
            AiElementsTheme {
                CompositionLocalProvider(LocalFileLoader provides FileLoader { loads++; null }) {
                    AgentRunHistory(base.copy(messages = listOf(reply)))
                }
            }
        }
        compose.onNodeWithTag("file-image").performClick()
        compose.onNodeWithTag("image-viewer").assertExists()
        compose.onNodeWithTag("image-close").performClick()
        compose.runOnIdle { assertEquals(0, loads) }
    }

    @Test fun ambiguousOrActiveInputDoesNotFallBackToTheLastMessage() {
        val reply = Message("reply", Role.ASSISTANT, listOf(TextPart("t", "must not be shown")))
        compose.setContent {
            AiElementsTheme {
                AgentRunHistory(base.copy(messages = listOf(reply, reply)))
                AgentRunHistory(base.copy(status = AgentTaskStatus.RUNNING, messages = listOf(reply)))
            }
        }
        compose.onNodeWithText("must not be shown").assertDoesNotExist()
    }

    @Test fun activeRowsShowProgressWithoutMountingApprovalControlsOrRemoteViews() {
        var decisions = 0
        var loads = 0
        val view = mutableStateOf(base.copy(status = AgentTaskStatus.QUEUED))
        compose.setContent {
            AiElementsTheme {
                CompositionLocalProvider(
                    LocalFileLoader provides FileLoader { loads++; null },
                    LocalToolDecision provides { _, _ -> decisions++ },
                ) { AgentRunProgress(view.value) }
            }
        }
        compose.onNodeWithText("Review").assertExists()
        val partial = ToolPart("read", "lookup", ToolState.INPUT_AVAILABLE, "{}", "reading file\nhalfway", preliminary = true)
        val reply = Message("answer", Role.ASSISTANT, listOf(
            partial, ToolPart("approval", "save", ToolState.APPROVAL_REQUESTED, "{}"),
            FilePart("file", "image/png", "https://example.org/private", "reference.png"),
            ReasoningPart("thought", "hidden reasoning"), DataPart("app", "form", JsonPrimitive("hidden form")),
        ))
        compose.runOnIdle {
            view.value = base.copy(messages = listOf(reply), status = AgentTaskStatus.WAITING_APPROVAL, approvalId = "approval")
        }
        compose.onNodeWithTag("agent-run-progress").performScrollToNode(hasTestTag("tool-lookup"))
        compose.onNodeWithText("halfway", useUnmergedTree = true).assertExists()
        compose.onNodeWithTag("tool-lookup").performClick()
        compose.onNodeWithText("reading file", substring = true, useUnmergedTree = true).assertExists()
        compose.onNodeWithTag("agent-run-progress").performScrollToNode(hasTestTag("tool-save"))
        compose.onNodeWithTag("tool-save").performClick()
        compose.onNodeWithTag("confirmation", useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithTag("approve", useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithText("hidden reasoning").assertDoesNotExist()
        compose.onNodeWithText("hidden form").assertDoesNotExist()
        compose.runOnIdle {
            assertEquals(0, decisions)
            assertEquals(0, loads)
            view.value = base.copy(messages = listOf(reply.copy(parts = listOf(TextPart("t", "done")))))
        }
        compose.onNodeWithTag("agent-run-history").assertExists()
        compose.onNodeWithText("done").assertExists()
    }
}

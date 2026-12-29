package dev.ai.elements.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.test.ext.junit.runners.AndroidJUnit4
import dev.ai.elements.core.chat.ChatState
import dev.ai.elements.ui.chat.Conversation
import dev.ai.elements.ui.chat.ConversationReport
import dev.ai.elements.ui.chat.LocalConversationReports
import dev.ai.elements.ui.theme.AiElementsTheme
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class ConversationReportsTest {
    @get:Rule val compose = createComposeRule()

    @Test fun latestReceiptWins_inATaskOnlyConversation_withoutRegenerationOrCheckpointControls() {
        val state = ChatState()
        val rows = listOf(
            ConversationReport("id", 10) { Text("older copy") },
            ConversationReport("second", 20) { Text("second result") },
            ConversationReport("id", 10) { Text("first result") },
        )
        compose.setContent {
            AiElementsTheme {
                CompositionLocalProvider(LocalConversationReports provides rows) {
                    Conversation(state, onRestoreCheckpoint = {})
                }
            }
        }
        compose.onNodeWithText("older copy").assertDoesNotExist()
        compose.onNodeWithText("first result").assertIsDisplayed()
        compose.onNodeWithText("second result").assertIsDisplayed()
        compose.onNodeWithTag("regenerate").assertDoesNotExist()
        compose.onNodeWithTag("checkpoint-restore").assertDoesNotExist()
        assertTrue(state.messages.isEmpty())
    }
}

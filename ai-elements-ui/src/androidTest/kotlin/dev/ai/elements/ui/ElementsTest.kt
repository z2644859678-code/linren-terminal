package dev.ai.elements.ui

import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.requiredWidth
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.click
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasStateDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onChildren
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToIndex
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import dev.ai.elements.core.chat.ChatState
import dev.ai.elements.core.chat.InputRequest
import dev.ai.elements.core.chat.InputResponse
import dev.ai.elements.core.chat.ToolDecision
import dev.ai.elements.core.model.DataPart
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.model.ToolKind
import dev.ai.elements.core.model.ToolPart
import dev.ai.elements.core.model.ToolState
import dev.ai.elements.ui.chat.BranchSelector
import dev.ai.elements.ui.chat.Chat
import dev.ai.elements.ui.chat.Checkpoint
import dev.ai.elements.ui.chat.Conversation
import dev.ai.elements.ui.chat.DataPartView
import dev.ai.elements.ui.chat.InputRequestCard
import dev.ai.elements.ui.chat.ModelOption
import dev.ai.elements.ui.chat.ModelSelector
import dev.ai.elements.ui.chat.Question
import dev.ai.elements.ui.chat.QuestionAnswer
import dev.ai.elements.ui.chat.QuestionOption
import dev.ai.elements.ui.chat.ToolCall
import dev.ai.elements.ui.chat.ToolPartView
import dev.ai.elements.ui.chat.rememberChat
import dev.ai.elements.ui.code.EnvironmentVariable
import dev.ai.elements.ui.code.EnvironmentVariables
import dev.ai.elements.core.model.SourcePart
import dev.ai.elements.ui.chat.Sources
import dev.ai.elements.ui.theme.AiElementsTheme
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/** Interaction contracts of individual elements (what callers rely on). */
@RunWith(AndroidJUnit4::class)
class ElementsTest {
    // Queue recompositions on the test clock. An unconfined rule can apply PDF
    // state changes from the renderer's IO thread and touch the Android view there.
    @get:Rule
    val compose = createComposeRule()

    private fun s(id: Int, vararg args: Any) = InstrumentationRegistry.getInstrumentation().targetContext.getString(id, *args)

    @OptIn(androidx.compose.ui.test.ExperimentalTestApi::class)
    @Test fun chat_oneLine_sendsAndStreamsAReply() {
        lateinit var chat: dev.ai.elements.core.chat.ChatController
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                chat = rememberChat { approver -> dev.ai.elements.core.provider.mock.MockAgentBackend(approver = approver, chunkDelayMs = 1) }
                Chat(chat)
            }
        }
        compose.onNodeWithTag("prompt-input").performClick().performTextInput("hello")
        compose.onNodeWithTag("send-button").performClick()
        compose.waitUntilExactlyOneExists(androidx.compose.ui.test.hasTestTag("regenerate"), 20_000)
        val messages = chat.state.value.messages
        assertEquals(listOf(Role.USER, Role.ASSISTANT), messages.map { it.role })
        assertEquals("hello", (messages.first().parts.single() as TextPart).text)
        assertTrue(messages.last().parts.isNotEmpty())
        // The text only: a real keyboard can leave composition annotations on the (empty) value.
        compose.onNodeWithTag("prompt-input").assert(
            androidx.compose.ui.test.SemanticsMatcher("prompt cleared") { it.config.getOrElseNullable(androidx.compose.ui.semantics.SemanticsProperties.EditableText) { null }?.text == "" },
        )
    }

    @Test fun theme_acceptsABrandColorScheme() {
        val brand = androidx.compose.material3.lightColorScheme(primary = androidx.compose.ui.graphics.Color(0xFF00897B))
        var primary: androidx.compose.ui.graphics.Color? = null
        compose.setContent {
            AiElementsTheme(dynamicColor = true, colorScheme = brand) { primary = androidx.compose.material3.MaterialTheme.colorScheme.primary }
        }
        compose.waitForIdle()
        assertEquals(androidx.compose.ui.graphics.Color(0xFF00897B), primary)
    }

    @Test fun renderers_overrideToolsAndDataAppWide() {
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                androidx.compose.runtime.CompositionLocalProvider(
                    dev.ai.elements.ui.chat.LocalAiElementsRenderers provides dev.ai.elements.ui.chat.AiElementsRenderers(
                        tools = mapOf("get_weather" to dev.ai.elements.ui.chat.ToolRenderer { part, _ -> androidx.compose.material3.Text("Weather card: ${part.output}") }),
                        data = mapOf("chart" to dev.ai.elements.ui.chat.DataRenderer { androidx.compose.material3.Text("Custom chart") }),
                    ),
                ) {
                    androidx.compose.foundation.layout.Column {
                        ToolPartView(ToolPart("w", "get_weather", ToolState.OUTPUT_AVAILABLE, "{}", output = "21°C"))
                        DataPartView(DataPart("c", "chart", kotlinx.serialization.json.JsonObject(emptyMap())))
                        ToolPartView(ToolPart("n", "notes__save", ToolState.OUTPUT_AVAILABLE, "{}", output = "ok", title = "Save note", source = "Notes"))
                    }
                }
            }
        }
        compose.onNodeWithText("Weather card: 21°C").assertExists()
        compose.onNodeWithText("Custom chart").assertExists()
        compose.onNodeWithText("Notes", useUnmergedTree = true).assertExists()
    }

    @Test fun customRenderer_receivesFullDecisionWithoutBooleanCallback() {
        var received: Pair<String, dev.ai.elements.core.chat.ToolDecision>? = null
        val decision = dev.ai.elements.core.chat.ToolDecision(
            approved = true,
            reason = "Reviewed",
            editedInput = kotlinx.serialization.json.Json.parseToJsonElement("""{"path":"safe.txt"}""") as kotlinx.serialization.json.JsonObject,
            remember = true,
        )
        val tool = ToolPart("write-1", "write_file", ToolState.APPROVAL_REQUESTED)
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                androidx.compose.runtime.CompositionLocalProvider(
                    dev.ai.elements.ui.chat.LocalAiElementsRenderers provides dev.ai.elements.ui.chat.AiElementsRenderers(
                        tools = mapOf("write_file" to dev.ai.elements.ui.chat.ToolRenderer { part, respond ->
                            androidx.compose.material3.Button(onClick = { respond?.invoke(part.id, decision) }) {
                                androidx.compose.material3.Text("Approve edited input")
                            }
                        }),
                    ),
                ) {
                    Conversation(
                        ChatState(messages = listOf(Message("reply", Role.ASSISTANT, listOf(tool)))),
                        onToolDecision = { id, answer -> received = id to answer },
                    )
                }
            }
        }
        compose.onNodeWithText("Approve edited input").performClick()
        compose.runOnIdle { assertEquals("write-1" to decision, received) }
    }

    @Test fun standaloneToolCall_acceptsFullDecisionCallback() {
        var received: dev.ai.elements.core.chat.ToolDecision? = null
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                dev.ai.elements.ui.chat.ToolCall(
                    ToolPart("write-2", "write_file", ToolState.APPROVAL_REQUESTED, "{}"),
                    onDecision = { received = it },
                )
            }
        }
        compose.onNodeWithText("Approve", substring = false).performClick()
        compose.runOnIdle { assertEquals(true, received?.approved) }
    }

    @Test fun dataPart_agUiState_rendersPlanAndKeepsOtherKeysAsJson() {
        val state = kotlinx.serialization.json.Json.parseToJsonElement(
            """{"plan":{"title":"Release","steps":[{"label":"Write notes","status":"complete"},{"label":"Tag","status":"active"}]},"cursor":3}""",
        )
        compose.setContent {
            AiElementsTheme(dynamicColor = false) { DataPartView(DataPart("s", DataPart.STATE, state)) }
        }
        compose.onNodeWithTag("data-plan").assertExists()
        compose.onNodeWithText("Write notes").assertExists()
        compose.onNodeWithText("data-state").assertExists()
        compose.onNodeWithText("Release").assertExists()
    }

    @Test fun reasoning_reportsExpansionStateAndRevealsDetail() {
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                dev.ai.elements.ui.chat.Reasoning(dev.ai.elements.core.model.ReasoningPart("step", "Check stock"))
            }
        }
        compose.onNodeWithText("Check stock").assertDoesNotExist()
        compose.onNode(hasStateDescription(s(R.string.ai_collapsed))).performClick()
        compose.onNode(hasStateDescription(s(R.string.ai_expanded))).assertExists()
        compose.onNodeWithText("Check stock").assertIsDisplayed()
        compose.onNode(hasStateDescription(s(R.string.ai_expanded))).performClick()
        compose.onNodeWithText("Check stock").assertDoesNotExist()
    }

    @Test fun question_multiSelect_submitsChosenIdsAndText() {
        var answer: QuestionAnswer? = null
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                Question(
                    prompt = "Targets?",
                    options = listOf(QuestionOption("a", "Android"), QuestionOption("w", "Wear"), QuestionOption("t", "TV")),
                    multiple = true,
                    onSubmit = { answer = it },
                )
            }
        }
        compose.onNodeWithTag("question-submit").assertIsNotEnabled()
        compose.onNodeWithTag("question-option-a").performClick()
        compose.onNodeWithTag("question-option-t").performClick()
        compose.onNodeWithTag("question-other").performTextInput("iOS")
        compose.onNodeWithTag("question-submit").assertIsEnabled().performClick()
        assertEquals(QuestionAnswer(listOf("a", "t"), "iOS"), answer)
    }

    @Test fun question_freeText_submitsOnceBeforeHostAcknowledgement() {
        val answers = mutableListOf<QuestionAnswer>()
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                Question("Destination?", emptyList(), onSubmit = { answers += it })
            }
        }
        compose.onNodeWithTag("question-other").performTextInput("  Kyoto  ")
        val click = requireNotNull(compose.onNodeWithTag("question-submit").fetchSemanticsNode().config[SemanticsActions.OnClick].action)
        compose.runOnIdle {
            click()
            click()
        }
        compose.onNodeWithTag("question-submit").assertDoesNotExist()
        compose.onNodeWithTag("question-other").assertIsNotEnabled()
        assertEquals(listOf(QuestionAnswer(emptyList(), "Kyoto")), answers)
    }

    @Test fun question_singleSelect_replacesChoice() {
        var answer: QuestionAnswer? = null
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                Question("Pick one", listOf(QuestionOption("x", "X"), QuestionOption("y", "Y")), onSubmit = { answer = it })
            }
        }
        compose.onNodeWithTag("question-other").performTextInput("Custom")
        compose.onNodeWithTag("question-option-x").performClick()
        compose.onNodeWithTag("question-option-y").performClick()
        compose.onNodeWithTag("question-submit").performClick()
        assertEquals(listOf("y"), answer?.selected)
        assertNull(answer?.text)
    }

    @Test fun workflowAndToolReportTheirExpansionState() {
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                androidx.compose.foundation.layout.Column {
                    dev.ai.elements.ui.chat.Plan("Review", "One step", emptyList())
                    ToolCall(ToolPart("call", "lookup", ToolState.OUTPUT_AVAILABLE, "{}"))
                }
            }
        }
        val plan = compose.onNodeWithText("Review")
        val tool = compose.onNodeWithTag("tool-lookup")
        plan.assert(hasStateDescription(s(R.string.ai_expanded))).performClick()
        plan.assert(hasStateDescription(s(R.string.ai_collapsed)))
        tool.assert(hasStateDescription(s(R.string.ai_collapsed))).performClick()
        tool.assert(hasStateDescription(s(R.string.ai_expanded)))
    }

    @Test fun toolCall_approvalButtonsReportTheDecision() {
        val decisions = mutableListOf<Boolean>()
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                ToolCall(ToolPart("t1", "copy_to_clipboard", ToolState.APPROVAL_REQUESTED, """{"text":"hi"}"""), onApproval = { decisions += it })
            }
        }
        compose.onNodeWithTag("approve", useUnmergedTree = true).performClick()
        compose.onNodeWithTag("deny", useUnmergedTree = true).performClick()
        assertEquals(listOf(true, false), decisions)
    }

    @Test fun inputRequest_schemaForm_validatesAndSubmitsTypedJson() {
        val schema = Json.parseToJsonElement(
            """{"type":"object","required":["party_size","time"],"properties":{
            "party_size":{"type":"integer","minimum":1,"maximum":12,"title":"Party Size"},
            "time":{"type":"string","title":"Time"},
            "seating":{"type":"string","enum":["indoor","outdoor"],"default":"indoor","title":"Seating"},
            "remind_me":{"type":"boolean","default":true,"title":"Remind Me"}}}""",
        ).jsonObject
        val answers = mutableListOf<InputResponse>()
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                InputRequestCard(InputRequest("q1", "Booking a table at Sora", schema, source = "Notes"), onRespond = { answers += it })
            }
        }
        compose.onNodeWithText("Booking a table at Sora").assertExists()
        compose.onNodeWithTag("input-submit").assertIsNotEnabled() // required fields are empty
        compose.onNodeWithTag("input-field-party_size").performTextInput("20")
        compose.onNodeWithTag("input-field-time").performTextInput("19:30")
        compose.onNodeWithTag("input-submit").assertIsNotEnabled() // above the maximum
        compose.onNodeWithTag("input-field-party_size").performTextReplacement("4")
        compose.onNodeWithTag("input-option-seating-outdoor").performClick()
        compose.onNodeWithTag("input-field-remind_me").performClick()
        compose.onNodeWithTag("input-submit").assertIsEnabled().performClick()
        compose.onNodeWithTag("input-decline").assertDoesNotExist()
        val expected = Json.parseToJsonElement("""{"party_size":4,"time":"19:30","seating":"outdoor","remind_me":false}""").jsonObject
        assertEquals(listOf(InputResponse.Accept(expected)), answers)
    }

    @Test fun inputRequest_declineResolvesOnlyOnce() {
        val answers = mutableListOf<InputResponse>()
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                InputRequestCard(InputRequest("confirm", "Continue?"), onRespond = { answers += it })
            }
        }
        compose.onNodeWithTag("input-decline").performClick()
        compose.onNodeWithTag("input-submit").assertDoesNotExist()
        assertEquals(listOf(InputResponse.Decline), answers)
    }

    /** A Pydantic AI Harness `ask_user_question` as its standard JSON Schema: options with meanings, and the user's own answer. */
    @Test fun inputRequest_questions_optionsDescriptionsAndOwnAnswer() {
        val schema = Json.parseToJsonElement(
            """{"type":"object","required":["Database","Features"],"properties":{
            "Database":{"title":"Database","description":"Which database?","type":"string","anyOf":[
                {"const":"SQLite","title":"SQLite","description":"Local file, no server"},{"const":"Postgres","title":"Postgres"},{"type":"string"}]},
            "Features":{"title":"Features","description":"What to include?","type":"array","minItems":1,"items":{"anyOf":[
                {"const":"Sign-in","title":"Sign-in"},{"const":"Search","title":"Search"},{"type":"string"}]}}}}""",
        ).jsonObject
        val answers = mutableListOf<InputResponse>()
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                InputRequestCard(InputRequest("q1", "Database · Features", schema), onRespond = { answers += it })
            }
        }
        compose.onNodeWithText("Local file, no server").assertExists()             // an option's meaning
        compose.onNodeWithTag("input-submit").assertIsNotEnabled()
        compose.onNodeWithTag("input-option-Database-SQLite").performClick()
        compose.onNodeWithTag("input-other-Database").performTextInput("DuckDB")   // the user's own answer replaces it
        compose.onNodeWithTag("input-option-Features-Search").performClick()
        compose.onNodeWithTag("input-option-Features-Sign-in").performClick()
        compose.onNodeWithTag("input-submit").assertIsEnabled().performClick()
        val expected = Json.parseToJsonElement("""{"Database":"DuckDB","Features":["Sign-in","Search"]}""").jsonObject
        assertEquals(listOf(InputResponse.Accept(expected)), answers)
    }

    @Test fun confirmation_deniesWithAReason_orApprovesEditedArguments() {
        val decisions = mutableListOf<Pair<String, ToolDecision>>()
        val part = ToolPart("t1", "save_note", ToolState.APPROVAL_REQUESTED, """{"title":"Milk"}""")
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                Conversation(
                    ChatState(messages = listOf(Message("a1", Role.ASSISTANT, listOf(part)))),
                    onToolApproval = { _, _ -> },
                    onToolDecision = { id, decision -> decisions += id to decision },
                )
            }
        }
        compose.onNodeWithTag("approval-more").performClick()
        compose.onNodeWithTag("deny-with-reason", useUnmergedTree = true).performClick()
        compose.onNodeWithTag("deny-reason").performTextInput("Not that note")
        compose.onNodeWithTag("deny-with-reason-send", useUnmergedTree = true).performClick()
        compose.onNodeWithText(s(R.string.ai_cancel)).performClick()
        compose.onNodeWithTag("approval-more").performClick()
        compose.onNodeWithTag("edit-and-approve", useUnmergedTree = true).performClick()
        compose.onNodeWithTag("edit-arguments").performTextReplacement("not json")
        compose.onNodeWithTag("edit-and-approve-send", useUnmergedTree = true).assertIsNotEnabled()
        compose.onNodeWithTag("edit-arguments").performTextReplacement("""{"title":"Groceries"}""")
        compose.onNodeWithTag("edit-and-approve-send", useUnmergedTree = true).performClick()
        assertEquals(
            listOf(
                "t1" to ToolDecision(false, reason = "Not that note"),
                "t1" to ToolDecision(true, editedInput = Json.parseToJsonElement("""{"title":"Groceries"}""").jsonObject),
            ),
            decisions,
        )
    }

    /** Landscape with the keyboard up leaves the composer very little height: one row, nothing squashed. */
    @Test fun promptInput_inAShortSpace_isOneRowWithAFullSizeSendButton() {
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                androidx.compose.foundation.layout.Box(androidx.compose.ui.Modifier.height(64.dp)) {
                    dev.ai.elements.ui.chat.PromptInput("hi", {}, {}, {}, false)
                }
            }
        }
        compose.onNodeWithTag("prompt-input").assertExists()
        val send = compose.onNodeWithTag("send-button").fetchSemanticsNode().size.height / compose.density.density
        assertTrue("send button squashed to $send dp", send >= 40f)
    }

    @Test fun confirmation_alwaysAllow_remembersForTheConversation() {
        val decisions = mutableListOf<ToolDecision>()
        val part = ToolPart("t1", "save_note", ToolState.APPROVAL_REQUESTED, "{}")
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                Conversation(
                    ChatState(messages = listOf(Message("a1", Role.ASSISTANT, listOf(part)))),
                    onToolApproval = { _, _ -> },
                    onToolDecision = { _, decision -> decisions += decision },
                )
            }
        }
        compose.onNodeWithTag("approval-more").performClick()
        compose.onNodeWithTag("approve-always", useUnmergedTree = true).performClick()
        assertEquals(listOf(ToolDecision(true, remember = true)), decisions)
    }

    @Test fun checkpoint_restoresOnlyAfterConfirming() {
        var restored = 0
        compose.setContent { AiElementsTheme(dynamicColor = false) { Checkpoint(onRestore = { restored++ }) } }
        compose.onNodeWithTag("checkpoint-restore").performClick()
        assertEquals("a tap alone must not restore", 0, restored)
        compose.onNodeWithText(s(R.string.ai_cancel)).performClick()
        assertEquals(0, restored)
        compose.onNodeWithTag("checkpoint-restore").performClick()
        compose.onNodeWithTag("checkpoint-confirm").performClick()
        assertEquals(1, restored)
    }

    @Test fun branchSelector_stepsWithinBounds() {
        compose.setContent {
            var index by remember { mutableIntStateOf(0) }
            AiElementsTheme(dynamicColor = false) { BranchSelector(index, 3, onSelect = { index = it }) }
        }
        compose.onNodeWithTag("branch-label").assertExists().assertTextEquals("1 / 3")
        compose.onNodeWithContentDescription(s(R.string.ai_next_version)).performClick()
        compose.onNodeWithContentDescription(s(R.string.ai_next_version)).performClick()
        compose.onNodeWithTag("branch-label").assertTextEquals("3 / 3")
        compose.onNodeWithContentDescription(s(R.string.ai_next_version)).assertIsNotEnabled()
    }

    @Test fun environmentVariables_masksSecretsUntilRevealed() {
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                EnvironmentVariables(listOf(EnvironmentVariable("API_KEY", "sk-secret-value"), EnvironmentVariable("MODE", "prod", secret = false)))
            }
        }
        compose.onNodeWithText("sk-secret-value").assertDoesNotExist()
        compose.onNodeWithText("prod").assertExists()
        compose.onNodeWithContentDescription(s(R.string.ai_show_value)).performClick()
        compose.onNodeWithText("sk-secret-value").assertExists()
        compose.onNodeWithContentDescription(s(R.string.ai_hide_value)).performClick()
        compose.onNodeWithText("sk-secret-value").assertDoesNotExist()
    }

    @Test fun modelSelector_filtersAndSelects() {
        var selected by mutableStateOf("a")
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                ModelSelector(
                    models = listOf(ModelOption("a", "Alpha", "One"), ModelOption("b", "Beta", "Two"), ModelOption("g", "Gamma", "Two")),
                    selectedId = selected,
                    onSelect = { selected = it.id },
                )
            }
        }
        compose.onNodeWithTag("model-selector").performClick()
        compose.onNode(hasText(s(R.string.ai_search_models))).performTextInput("gam")
        compose.onNodeWithTag("model-option-b").assertDoesNotExist()
        compose.onNodeWithTag("model-option-g").performClick()
        compose.waitForIdle()
        assertEquals("g", selected)
        compose.onNodeWithTag("model-selector").assertExists()
        compose.onNode(hasText("Gamma")).assertExists()
    }

    @Test fun subagent_opensForNestedApproval_andAnswersWithTheNestedCallId() {
        val approvals = mutableListOf<Pair<String, Boolean>>()
        val nested = Message("sub", Role.ASSISTANT, listOf(ToolPart("inner-1", "notes__save_note", ToolState.APPROVAL_REQUESTED, "{}", title = "Save note", source = "Notes")))
        val call = ToolPart("call-1", "delegate_task", ToolState.INPUT_AVAILABLE, """{"agent_name":"researcher","task":"Save a note"}""", subagent = nested, kind = ToolKind.Delegation("researcher", "Save a note"))
        compose.setContent {
            AiElementsTheme(dynamicColor = false) { ToolPartView(call, onToolApproval = { id, ok -> approvals += id to ok }) }
        }
        compose.onNodeWithTag("subagent-researcher").assert(hasStateDescription(s(R.string.ai_expanded)))
        // The task must remain its own readable node outside the clickable header.
        compose.onNodeWithText(s(R.string.ai_approve)).assert(!hasAnyAncestor(hasTestTag("subagent-researcher")))
        // Opened by itself: the task and the nested confirmation are visible.
        compose.onNodeWithText("Save a note").assertExists()
        compose.onNodeWithText(s(R.string.ai_approve)).performClick()
        assertEquals(listOf("inner-1" to true), approvals)
    }

    @Test fun subagent_collapsedSummaryShowsTheAnswer() {
        val nested = Message("sub", Role.ASSISTANT, listOf(TextPart("t", "**AG-UI** streams agent events.")))
        val call = ToolPart("call-2", "delegate_task", ToolState.OUTPUT_AVAILABLE, """{"agent_name":"researcher","task":"Explain"}""", output = "AG-UI streams agent events.", subagent = nested, kind = ToolKind.Delegation("researcher", "Explain"))
        compose.setContent { AiElementsTheme(dynamicColor = false) { ToolPartView(call) } }
        compose.onNodeWithTag("subagent-activity", useUnmergedTree = true).assertTextEquals("AG-UI streams agent events.")
    }

    /** Links in content open in a Custom Tab (the browser inside the app), not by leaving the app. */
    @Test
    fun sourceLink_opensInACustomTab() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        var launched: android.content.Intent? = null
        // Intercepts the launch (a non-null result blocks it), so no browser opens during the test.
        val monitor = object : android.app.Instrumentation.ActivityMonitor() {
            override fun onStartActivity(intent: android.content.Intent): android.app.Instrumentation.ActivityResult? {
                if (intent.action != android.content.Intent.ACTION_VIEW) return null
                launched = intent
                return android.app.Instrumentation.ActivityResult(0, null)
            }
        }
        instrumentation.addMonitor(monitor)
        try {
            compose.setContent {
                AiElementsTheme(dynamicColor = false) { Sources(listOf(SourcePart("s1", "https://example.com/doc", "Example doc"))) }
            }
            compose.onNodeWithText("Example doc").performClick()
            compose.waitUntil(5_000) { launched != null }
            assertEquals("https://example.com/doc", launched?.dataString)
            assertTrue("not a Custom Tabs intent", launched?.hasExtra(androidx.browser.customtabs.CustomTabsIntent.EXTRA_SESSION) == true)
        } finally {
            instrumentation.removeMonitor(monitor)
        }
    }

    @Test fun sendingInsideSubcomposition_requestsLatestWithoutReentrantLayout() {
        var messages by mutableStateOf(List(36) { n ->
            Message("u$n", Role.USER, listOf(TextPart("t", "question $n")))
        })
        compose.setContent {
            AiElementsTheme(dynamicColor = false) {
                androidx.compose.foundation.layout.BoxWithConstraints {
                    Conversation(ChatState(messages = messages), modifier = Modifier.height(maxHeight / 2))
                }
            }
        }
        compose.onNodeWithText("question 35").assertIsDisplayed()
        compose.onNodeWithTag("conversation").performScrollToIndex(0)
        compose.onNodeWithText("question 0").assertIsDisplayed()
        compose.runOnIdle {
            messages = messages + Message("new", Role.USER, listOf(TextPart("t", "new request")))
        }
        compose.onNodeWithText("new request").assertIsDisplayed()
    }

    /** Opening another conversation shows its end in the very first frame, without scrolling to it. */
    @Test
    fun openingAConversation_startsAtItsEnd() {
        fun chat(name: String, turns: Int) = ChatState(
            messages = (0 until turns).flatMap { i ->
                listOf(
                    Message("$name-u$i", Role.USER, listOf(TextPart("t", "$name question $i"))),
                    Message("$name-a$i", Role.ASSISTANT, listOf(TextPart("t", "$name answer $i\n\nA paragraph long enough to take a few lines on a phone screen, so that the conversation is taller than the viewport."))),
                )
            },
        )
        var state by mutableStateOf(chat("short", 2))
        compose.setContent { AiElementsTheme(dynamicColor = false) { Conversation(state) } }
        compose.waitForIdle()
        compose.mainClock.autoAdvance = false
        state = chat("long", 30)
        compose.mainClock.advanceTimeByFrame()
        // The first frame after the switch: the last reply is laid out at the bottom, the first is not composed.
        compose.onNodeWithText("long answer 29", substring = true).assertIsDisplayed()
        compose.onAllNodesWithText("long question 0").fetchSemanticsNodes().let { assertTrue("the start is composed: ${it.size}", it.isEmpty()) }
        compose.mainClock.autoAdvance = true
    }
}

/** Taps the middle of the first occurrence of [substring] inside this Text node. */
private fun SemanticsNodeInteraction.performTouchInputOnText(substring: String) {
    val node = fetchSemanticsNode()
    val layouts = mutableListOf<TextLayoutResult>()
    node.config[SemanticsActions.GetTextLayoutResult].action?.invoke(layouts)
    val layout = layouts.first()
    val start = layout.layoutInput.text.text.indexOf(substring)
    require(start >= 0) { "'$substring' not found" }
    val box = layout.getBoundingBox(start + substring.length / 2)
    performTouchInput { click(Offset(box.center.x, box.center.y)) }
}

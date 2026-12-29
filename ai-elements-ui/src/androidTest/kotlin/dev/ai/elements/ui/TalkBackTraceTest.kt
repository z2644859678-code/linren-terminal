package dev.ai.elements.ui

import android.accessibilityservice.AccessibilityServiceInfo
import android.app.UiAutomation
import android.content.ComponentName
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.view.accessibility.AccessibilityManager
import android.view.accessibility.AccessibilityNodeInfo
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.mutableStateOf
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.runner.lifecycle.ActivityLifecycleMonitorRegistry
import androidx.test.runner.lifecycle.Stage
import dev.ai.elements.core.chat.ChatState
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.model.ToolKind
import dev.ai.elements.core.model.ToolPart
import dev.ai.elements.core.model.ToolState
import dev.ai.elements.ui.chat.Conversation
import dev.ai.elements.ui.theme.AiElementsTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test

/**
 * Opt in with `-e talkback true` on a device with TalkBack enabled. Swipe right after the
 * delegation header receives focus and stop at Approve. An emulator driver can use the
 * TraceGestures log marker to perform each swipe through its virtual touch screen.
 */
class TalkBackTraceTest {
    @Test fun nestedRunKeepsReadingFocusAsTheConversationGrows() = checkFocus(walkToButton = true)

    @Test fun focusedApprovalSurvivesConversationUpdate() = checkFocus(walkToButton = false)

    private fun checkFocus(walkToButton: Boolean) {
        assumeTrue(InstrumentationRegistry.getArguments().getString("talkback") == "true")
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val automation = instrumentation.getUiAutomation(UiAutomation.FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES)
        fun shell(command: String) = ParcelFileDescriptor.AutoCloseInputStream(
            automation.executeShellCommand(command),
        ).bufferedReader().use { it.readText() }
        val context = instrumentation.targetContext
        val accessibility = context.getSystemService(AccessibilityManager::class.java)
        check(accessibility.isTouchExplorationEnabled && accessibility
            .getEnabledAccessibilityServiceList(AccessibilityServiceInfo.FEEDBACK_SPOKEN)
            .any { it.resolveInfo.serviceInfo.packageName == "com.google.android.marvin.talkback" }) {
            "Enable TalkBack and touch exploration before running this test"
        }
        val component = ComponentName(context, ComponentActivity::class.java).flattenToString()
        check(shell("am start -W -n $component").contains("Status: ok"))
        val history = (0 until 40).map { Message("u$it", Role.USER, listOf(TextPart("text", "Earlier question $it"))) }
        val inner = ToolPart("approval", "save", ToolState.APPROVAL_REQUESTED, "{}", title = "Save report")
        val delegation = ToolPart("parent", "delegate", ToolState.INPUT_AVAILABLE,
            kind = ToolKind.Delegation("Research assistant", "Check the report"),
            subagent = Message("child", Role.ASSISTANT, listOf(inner)))
        val state = mutableStateOf(ChatState(messages = history + Message("run", Role.ASSISTANT, listOf(delegation))))
        instrumentation.runOnMainSync {
            val activity = ActivityLifecycleMonitorRegistry.getInstance().getActivitiesInStage(Stage.RESUMED)
                .filterIsInstance<ComponentActivity>().single()
            activity.setContent { AiElementsTheme { Conversation(state.value, onToolApproval = { _, _ -> }) } }
        }

        fun nodes(root: AccessibilityNodeInfo?): Sequence<AccessibilityNodeInfo> = sequence {
            if (root != null) {
                yield(root)
                for (i in 0 until root.childCount) yieldAll(nodes(root.getChild(i)))
            }
        }
        fun label(node: AccessibilityNodeInfo?) = nodes(node).flatMap {
            listOfNotNull(it.text, it.contentDescription).asSequence()
        }.joinToString(" ")
        fun focusedNode() = automation.rootInActiveWindow?.findFocus(AccessibilityNodeInfo.FOCUS_ACCESSIBILITY)
        fun focusedLabel() = label(focusedNode())
        val deadline = SystemClock.elapsedRealtime() + 15_000
        var header: AccessibilityNodeInfo? = null
        while (header == null && SystemClock.elapsedRealtime() < deadline) {
            header = nodes(automation.rootInActiveWindow).lastOrNull {
                it.isVisibleToUser && it.isClickable && "Research assistant" in label(it)
            }
            if (header == null) SystemClock.sleep(200)
        }
        checkNotNull(header) { "Delegation header unavailable: ${label(automation.rootInActiveWindow).take(1800)}" }
        instrumentation.waitForIdleSync()
        // The main looper can be idle before TalkBack picks the first visible message.
        // Let that initial accessibility event settle before moving focus in either scenario.
        automation.waitForIdle(500, 5_000)
        val approve = context.getString(R.string.ai_approve)
        if (walkToButton) {
            assertTrue(header.performAction(AccessibilityNodeInfo.ACTION_ACCESSIBILITY_FOCUS))
            SystemClock.sleep(400)
            assertTrue("Starting focus: ${focusedLabel()}", "Research assistant" in focusedLabel())
            val labels = mutableListOf<String>()
            for (step in 1..18) {
                val previous = focusedLabel()
                android.util.Log.i("TraceGestures", "TRACE_SWIPE $step")
                val until = SystemClock.elapsedRealtime() + 5000
                while (focusedLabel() == previous && SystemClock.elapsedRealtime() < until) SystemClock.sleep(60)
                labels += focusedLabel()
                if (labels.last().trim() == approve && focusedNode()?.isClickable == true) break
            }
            android.util.Log.i("TraceGestures", "Traversal: $labels")
            val task = labels.indexOfFirst { "Check the report" in it }
            val tool = labels.indexOfFirst { it.startsWith("Save report") }
            assertTrue("Traversal: $labels", task >= 0 && tool > task && labels.last().trim() == approve && focusedNode()?.isClickable == true)
        } else {
            val button = nodes(automation.rootInActiveWindow).single {
                it.isVisibleToUser && it.isClickable && label(it).trim() == approve
            }
            assertTrue(button.performAction(AccessibilityNodeInfo.ACTION_ACCESSIBILITY_FOCUS))
            SystemClock.sleep(400)
            assertEquals(approve, focusedLabel().trim())
        }
        val anchor = focusedLabel()
        instrumentation.runOnMainSync {
            state.value = state.value.copy(messages = state.value.messages + Message("later", Role.ASSISTANT, listOf(TextPart("new", "Later update"))))
        }
        instrumentation.waitForIdleSync()
        SystemClock.sleep(600)
        assertEquals(anchor, focusedLabel())
    }
}

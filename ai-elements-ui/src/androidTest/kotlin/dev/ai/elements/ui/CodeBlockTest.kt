package dev.ai.elements.ui

import androidx.compose.foundation.layout.requiredWidth
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.platform.ClipboardManager
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.ExperimentalTestApi
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.captureToImage
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performClick
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.filters.SdkSuppress
import androidx.test.platform.app.InstrumentationRegistry
import dev.ai.elements.ui.markdown.CodeBlock
import dev.ai.elements.ui.markdown.CodeBlockOptions
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiElementStyles
import dev.ai.elements.ui.theme.AiElementsTheme
import dev.ai.elements.ui.theme.AiSurfaceStyle
import dev.ai.elements.ui.theme.ProvideAiElementStyle
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class CodeBlockTest {
    @get:Rule val compose = createComposeRule()

    private fun layout(): TextLayoutResult {
        val node = compose.onNodeWithTag("code-source", useUnmergedTree = true).fetchSemanticsNode()
        return compose.runOnIdle {
            val layouts = mutableListOf<TextLayoutResult>()
            check(node.config[SemanticsActions.GetTextLayoutResult].action?.invoke(layouts) == true)
            layouts.single()
        }
    }

    @Suppress("DEPRECATION")
    @Test fun narrowRtlHeaderWrapsIndependentlyAndCopiesOnlyOriginalSource() {
        val source = "first\n\n" + "abcdefgh".repeat(12) + "\n"
        var copied: String? = null
        compose.setContent {
            val original = LocalClipboardManager.current
            val clipboard = remember {
                object : ClipboardManager by original {
                    override fun setText(annotatedString: AnnotatedString) { copied = annotatedString.text }
                }
            }
            var wrap by remember { mutableStateOf(false) }
            AiElementsTheme {
                CompositionLocalProvider(
                    LocalClipboardManager provides clipboard,
                    LocalLayoutDirection provides LayoutDirection.Rtl,
                    LocalDensity provides Density(LocalDensity.current.density, fontScale = 1.3f),
                ) {
                    CodeBlock(
                        source, "text",
                        CodeBlockOptions(
                            title = "sample/long/path/Program.kt", wrap = wrap, lineNumbers = true, startLine = 90,
                            highlightedLines = listOf(2..2), removedLines = listOf(1..1), addedLines = listOf(3..3),
                        ),
                        modifier = Modifier.requiredWidth(240.dp),
                    ) {
                        TextButton(onClick = { wrap = !wrap }, modifier = Modifier.testTag("wrap")) { Text("Wrap") }
                    }
                }
            }
        }
        val unwrapped = layout()
        assertEquals(source, unwrapped.layoutInput.text.text)
        assertEquals(LayoutDirection.Ltr, unwrapped.layoutInput.layoutDirection)
        compose.onNodeWithTag("wrap").assertIsDisplayed().performClick()
        assertTrue(layout().lineCount > unwrapped.lineCount)
        val node = compose.onNodeWithTag("code-source", useUnmergedTree = true).fetchSemanticsNode()
        val state = node.config[SemanticsProperties.StateDescription]
        val resources = InstrumentationRegistry.getInstrumentation().targetContext.resources
        assertTrue(state.contains(resources.getString(R.string.ai_code_removed, "90")))
        assertTrue(state.contains(resources.getString(R.string.ai_code_added, "92")))
        compose.onNodeWithTag("code-copy").assertIsDisplayed().performClick()
        compose.runOnIdle { assertEquals(source, copied) }
    }

    @OptIn(ExperimentalTestApi::class)
    @SdkSuppress(minSdkVersion = 26)
    @Test fun explicitDiffTintsAndGutterMarksRemainVisibleOnBothSurfaceTones() {
        var dark by mutableStateOf(false)
        var reversed by mutableStateOf(false)
        compose.setContent {
            AiElementsTheme {
                val surface = AiSurfaceStyle(
                    if (dark) Color.Black else Color.White, if (dark) Color.White else Color.Black,
                    RectangleShape, accentColor = if (dark) Color.Cyan else Color.Blue,
                )
                ProvideAiElementStyle(AiElementStyles.Plain.withSurface(AiElementSlot.Code, surface)) {
                    CodeBlock(
                        "x\nx\nx\nx", null,
                        CodeBlockOptions(
                            wrap = true, compact = true,
                            addedLines = listOf(if (reversed) 2..2 else 1..1),
                            removedLines = listOf(if (reversed) 1..1 else 2..2),
                            highlightedLines = listOf(3..3),
                        ),
                        modifier = Modifier.requiredWidth(240.dp),
                    )
                }
            }
        }
        for (night in listOf(false, true)) {
            compose.runOnIdle { dark = night }
            val text = layout()
            val block = compose.onNodeWithTag("code-rendering")
            val image = block.captureToImage().asAndroidBitmap()
            val sourceLeft = compose.onNodeWithTag("code-source", useUnmergedTree = true)
                .fetchSemanticsNode().boundsInRoot.left - block.fetchSemanticsNode().boundsInRoot.left
            val backgrounds = (0..3).map { line ->
                val top = text.getLineTop(line).toInt()
                val bottom = text.getLineBottom(line).toInt()
                val fill = image.getPixel(image.width / 2, (top + bottom) / 2)
                if (line < 3) {
                    val marker = (top + 1 until bottom - 1).any { y ->
                        (1 until sourceLeft.toInt()).any { x -> image.getPixel(x, y) != fill }
                    }
                    assertTrue("Missing non-color line marker at $line", marker)
                }
                fill
            }
            assertEquals(4, backgrounds.distinct().size)
            // The source, font and viewport remain identical. No new text measurement is required.
            compose.runOnIdle { reversed = !reversed }
            val changed = block.captureToImage().asAndroidBitmap()
            for (line in 0..1) {
                val y = ((text.getLineTop(line) + text.getLineBottom(line)) / 2).toInt()
                assertEquals(backgrounds[1 - line], changed.getPixel(changed.width / 2, y))
            }
        }
    }
}

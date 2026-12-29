package dev.ai.elements.ui

import androidx.compose.material3.Shapes
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.ai.elements.ui.theme.AiContrast
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiElementStyles
import dev.ai.elements.ui.theme.AiPalette
import dev.ai.elements.ui.theme.AiSpacing
import dev.ai.elements.ui.theme.AiSurfaceStyle
import dev.ai.elements.ui.theme.aiColorScheme
import dev.ai.elements.ui.theme.bloomStyle
import dev.ai.elements.ui.theme.inkStyle
import dev.ai.elements.ui.theme.mistStyle
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class ElementStylesTest {
    private val roles = with(AiElementSlot) {
        mapOf(
            "bubble" to UserBubble, "composer" to Composer, "suggestion" to Suggestion, "hero" to Hero,
            "tool" to Tool, "approval" to Approval, "task" to Task, "report" to Report, "code" to Code, "plan" to Plan,
            "form" to Form, "developer" to Developer, "generated" to Generated, "media" to Media,
        )
    }

    @Test fun plainHasNoOverridesAndLocalChangesDoNotLeak() {
        val plain = AiElementStyles.Plain
        roles.values.forEach { assertNull(plain[it]) }
        assertEquals(AiSpacing.turn, plain.turnSpacing)
        assertEquals(TextStyle.Default, plain.body)
        val hostCard = AiElementSlot()
        val look = AiSurfaceStyle(Color.White, Color.Black, Shapes().small)
        val page = plain.withSurface(hostCard, look).withConversation(12.dp, TextStyle(fontSize = 17.sp))
        val section = page.withSurface(AiElementSlot.UserBubble, look.copy(containerColor = Color.Yellow))
        assertNotSame(look, section[AiElementSlot.UserBubble])
        assertSame(look, section[hostCard])
        assertNull(section[AiElementSlot()])
        assertNull(page[AiElementSlot.UserBubble])
        assertNull(plain[hostCard])
        assertNull(section.withSurface(hostCard, null)[hostCard])
        assertEquals(12.dp, section.turnSpacing)
        assertEquals(17.sp, section.body.fontSize)
        assertThrows(IllegalArgumentException::class.java) { page.withConversation((-1).dp) }
        assertThrows(IllegalArgumentException::class.java) { look.copy(shadowElevation = androidx.compose.ui.unit.Dp.Unspecified) }
    }

    @Test fun allPresetsKeepReadablePairsInEveryBundledScheme() {
        val problems = mutableListOf<String>()
        for (palette in AiPalette.entries) for (dark in listOf(false, true)) for (contrast in AiContrast.entries) {
            val colors = aiColorScheme(palette, dark, contrast)
            val styles = mapOf(
                "bloom" to bloomStyle(colors, Shapes()), "ink" to inkStyle(colors, Shapes()),
                "mist" to mistStyle(colors, translucentComposer = false),
            )
            for ((name, style) in styles) for ((key, role) in roles) {
                val surface = requireNotNull(style[role])
                assertEquals(1f, surface.containerColor.alpha)
                val foregrounds = if (role == AiElementSlot.Hero) {
                    listOf(surface.contentColor) // accent is used only for decorative petals
                } else listOf(surface.contentColor, surface.supportingColor, surface.accentColor)
                for (foreground in foregrounds) {
                    val a = foreground.luminance()
                    val b = surface.containerColor.luminance()
                    val ratio = (maxOf(a, b) + 0.05f) / (minOf(a, b) + 0.05f)
                    if (ratio < 4.5f) problems += "$name/$key $palette dark=$dark $contrast $foreground $ratio"
                }
            }
        }
        assertTrue(problems.take(10).joinToString("\n"), problems.isEmpty())
    }
}

package dev.ai.elements.ui.theme

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.ExperimentalMaterial3ExpressiveApi
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.remember
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Outline
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * An identity key for a visual role, independent of the message or tool that uses it.
 * For an app-owned component, keep one key in a top-level val and read it from
 * [LocalAiElementStyle]. Adding a role does not require a new theme constructor.
 */
@Immutable
class AiElementSlot {
    companion object {
        val UserBubble = AiElementSlot()
        val Composer = AiElementSlot()
        val Suggestion = AiElementSlot()
        val Hero = AiElementSlot()
        val Tool = AiElementSlot()
        val Approval = AiElementSlot()
        val Task = AiElementSlot()
        val Report = AiElementSlot()
        /** Compact agent activity. Defaults to Task while active and Report after delivery. */
        val Timeline = AiElementSlot()
        val Code = AiElementSlot()
        val Plan = AiElementSlot()
        val Developer = AiElementSlot()
        val Diagram = AiElementSlot()
        val Generated = AiElementSlot()
        val Form = AiElementSlot()
        val Media = AiElementSlot()
    }
}

/**
 * Visual treatment for one surface. Supply a foreground that contrasts with its container.
 * [accentColor] is used for emphasis, [supportingColor] for secondary text. [decorated]
 * opts into extra visual details such as task status icon backgrounds. Touch targets,
 * labels, callbacks and error semantics do not depend on decoration.
 */
@Immutable
data class AiSurfaceStyle(
    val containerColor: Color,
    val contentColor: Color,
    val shape: Shape,
    val accentColor: Color = contentColor,
    val supportingColor: Color = contentColor,
    val border: BorderStroke? = null,
    val shadowElevation: Dp = 0.dp,
    val decorated: Boolean = false,
) {
    init { require(shadowElevation.value.isFinite() && shadowElevation >= 0.dp) }
}

/**
 * Immutable overrides for a subtree. Start with [AiElementStyles.Plain] or a Material-based
 * preset. Missing slots retain the individual components' original Material defaults.
 */
@Immutable
class AiElementStyle private constructor(
    private val surfaces: Map<AiElementSlot, AiSurfaceStyle>,
    val turnSpacing: Dp,
    val body: TextStyle,
    val shapes: Shapes?,
    val typography: Typography?,
) {
    constructor() : this(emptyMap(), AiSpacing.turn, TextStyle.Default, null, null)

    /** Return the explicit treatment for [slot], or null for the component's default. */
    operator fun get(slot: AiElementSlot): AiSurfaceStyle? = surfaces[slot]

    /** Replace a single role, or pass null to remove it without changing any other role. */
    fun withSurface(slot: AiElementSlot, surface: AiSurfaceStyle?): AiElementStyle =
        AiElementStyle(if (surface == null) surfaces - slot else surfaces + (slot to surface), turnSpacing, body, shapes, typography)

    /** Override Material defaults for buttons, forms and other native children in this scope. */
    fun withMaterial(shapes: Shapes? = this.shapes, typography: Typography? = this.typography): AiElementStyle =
        AiElementStyle(surfaces, turnSpacing, body, shapes, typography)

    /** Space between turns and overrides merged onto the host's message text style. */
    fun withConversation(turnSpacing: Dp = this.turnSpacing, body: TextStyle = this.body): AiElementStyle {
        require(turnSpacing.value.isFinite() && turnSpacing >= 0.dp)
        return AiElementStyle(surfaces, turnSpacing, body, shapes, typography)
    }
}

/** Read the nearest style from a custom renderer without depending on the demo or a runtime. */
val LocalAiElementStyle = staticCompositionLocalOf { AiElementStyles.Plain }

/** Scope a style to a screen, conversation or individual element. Does not recreate the chat. */
@OptIn(ExperimentalMaterial3ExpressiveApi::class)
@Composable
fun ProvideAiElementStyle(style: AiElementStyle, content: @Composable () -> Unit) {
    // Use a single composition path, even for Plain. A preset change must never recreate a draft,
    // its active approval or the lazy-list state. Keep the host color and motion schemes.
    CompositionLocalProvider(LocalAiElementStyle provides style) {
        MaterialTheme(
            colorScheme = MaterialTheme.colorScheme,
            motionScheme = MaterialTheme.motionScheme,
            shapes = style.shapes ?: MaterialTheme.shapes,
            typography = style.typography ?: MaterialTheme.typography,
            content = content,
        )
    }
}

/** Resolve presets inside your current Material theme. Neither preset replaces the host palette. */
object AiElementStyles {
    /** Original layout, shapes, colors and type. The default for existing library call sites. */
    val Plain = AiElementStyle()

    /** Rounded tonal cards, a strong user bubble and an elevated input with a fine gradient rim. */
    @Composable
    fun bloom(): AiElementStyle {
        val colors = MaterialTheme.colorScheme
        val shapes = MaterialTheme.shapes
        val type = MaterialTheme.typography
        return remember(colors, shapes, type) {
            bloomStyle(colors, shapes).withMaterial(
                shapes = shapes.copy(small = RoundedCornerShape(16.dp), medium = RoundedCornerShape(20.dp)),
                typography = type.copy(
                    titleMedium = type.titleMedium.copy(fontWeight = FontWeight.SemiBold),
                    titleSmall = type.titleSmall.copy(fontWeight = FontWeight.SemiBold),
                    labelLarge = type.labelLarge.copy(fontWeight = FontWeight.SemiBold),
                ),
            )
        }
    }

    /** Quiet, outlined surfaces and compact editorial spacing with a contrasting user bubble. */
    @Composable
    fun ink(): AiElementStyle {
        val colors = MaterialTheme.colorScheme
        val shapes = MaterialTheme.shapes
        val type = MaterialTheme.typography
        return remember(colors, shapes, type) {
            val crisp = shapes.copy(
                extraSmall = RoundedCornerShape(4.dp), small = RoundedCornerShape(8.dp),
                medium = RoundedCornerShape(10.dp), large = RoundedCornerShape(12.dp),
                extraLarge = RoundedCornerShape(16.dp),
            )
            inkStyle(colors, crisp).withMaterial(
                shapes = crisp,
                typography = type.copy(
                    titleMedium = type.titleMedium.copy(fontWeight = FontWeight.Bold, letterSpacing = 0.sp),
                    titleSmall = type.titleSmall.copy(fontWeight = FontWeight.Bold, letterSpacing = 0.sp),
                    labelLarge = type.labelLarge.copy(letterSpacing = 0.sp),
                ),
            )
        }
    }

    /**
     * Smooth corners, luminous rims and lightly raised cards. The input can let a small amount
     * of a known backdrop through. Leave it opaque over busy content or at high contrast.
     * No backdrop capture, blur support or extra Android version is required.
     */
    @Composable
    fun mist(translucentComposer: Boolean = false): AiElementStyle {
        val colors = MaterialTheme.colorScheme
        val shapes = MaterialTheme.shapes
        val type = MaterialTheme.typography
        return remember(colors, shapes, type, translucentComposer) {
            mistStyle(colors, translucentComposer).withMaterial(
                shapes = shapes.copy(
                    small = RoundedCornerShape(14.dp), medium = RoundedCornerShape(18.dp),
                    large = RoundedCornerShape(26.dp), extraLarge = RoundedCornerShape(32.dp),
                ),
                typography = type.copy(
                    titleMedium = type.titleMedium.copy(fontWeight = FontWeight.SemiBold, letterSpacing = 0.sp),
                    titleSmall = type.titleSmall.copy(letterSpacing = 0.sp),
                ),
            )
        }
    }
}

internal fun bloomStyle(c: ColorScheme, shapes: Shapes): AiElementStyle {
    val paper = AiSurfaceStyle(
        c.surfaceContainerLowest, c.onSurface, shapes.large, c.primary, c.onSurfaceVariant,
        border = BorderStroke(1.dp, c.outlineVariant.copy(alpha = .52f)),
        decorated = true,
    )
    val edge = BorderStroke(
        1.dp,
        Brush.linearGradient(listOf(c.primary.copy(alpha = .64f), c.outlineVariant, c.tertiary.copy(alpha = .50f))),
    )
    val card = paper.copy(containerColor = c.surfaceContainerLow, border = null)
    return AiElementStyles.Plain
        .withConversation(AiSpacing.xl, TextStyle(fontSize = 16.sp, lineHeight = 24.sp))
        .withSurface(AiElementSlot.UserBubble, AiSurfaceStyle(
            c.primary, c.onPrimary, RoundedCornerShape(24.dp, 24.dp, 8.dp, 24.dp), decorated = true,
        ))
        .withSurface(AiElementSlot.Composer, paper.copy(shape = shapes.extraLarge, border = edge, shadowElevation = 3.dp))
        .withSurface(AiElementSlot.Hero, AiSurfaceStyle(c.primary, c.onPrimary, shapes.extraLarge, c.tertiary, decorated = true))
        .withSurface(AiElementSlot.Suggestion, paper.copy(shape = shapes.medium))
        .withSurface(AiElementSlot.Task, card)
        .withSurface(AiElementSlot.Report, paper.copy(border = edge))
        .withSurface(AiElementSlot.Timeline, card.copy(shape = shapes.medium))
        .withSurface(AiElementSlot.Tool, card.copy(shape = shapes.medium))
        .withSurface(AiElementSlot.Approval, paper.copy(border = BorderStroke(1.dp, c.primary)))
        .withSurface(AiElementSlot.Plan, card)
        .withSurface(AiElementSlot.Code, card.copy(shape = shapes.medium))
        .withSurface(AiElementSlot.Form, paper)
        .withSurface(AiElementSlot.Developer, paper)
        .withSurface(AiElementSlot.Diagram, paper)
        .withSurface(AiElementSlot.Generated, paper)
        .withSurface(AiElementSlot.Media, paper)
}

internal fun inkStyle(c: ColorScheme, shapes: Shapes): AiElementStyle {
    val page = AiSurfaceStyle(
        c.surface, c.onSurface, shapes.small, c.primary, c.onSurfaceVariant,
        border = BorderStroke(1.dp, c.outlineVariant),
    )
    val strong = page.copy(border = BorderStroke(1.dp, c.onSurface))
    val reverse = AiSurfaceStyle(c.inverseSurface, c.inverseOnSurface, shapes.small)
    return AiElementStyles.Plain
        .withConversation(AiSpacing.l, TextStyle(letterSpacing = 0.sp, lineHeight = 23.sp))
        .withSurface(AiElementSlot.UserBubble, reverse)
        .withSurface(AiElementSlot.Composer, strong)
        .withSurface(AiElementSlot.Hero, reverse)
        .withSurface(AiElementSlot.Suggestion, page)
        .withSurface(AiElementSlot.Task, page)
        .withSurface(AiElementSlot.Report, page.copy(shape = shapes.extraSmall))
        .withSurface(AiElementSlot.Timeline, page.copy(shape = shapes.small))
        .withSurface(AiElementSlot.Tool, page)
        .withSurface(AiElementSlot.Approval, strong)
        .withSurface(AiElementSlot.Plan, page)
        .withSurface(AiElementSlot.Code, page.copy(containerColor = c.surfaceContainerLow))
        .withSurface(AiElementSlot.Form, page)
        .withSurface(AiElementSlot.Developer, page)
        .withSurface(AiElementSlot.Diagram, page)
        .withSurface(AiElementSlot.Generated, page)
        .withSurface(AiElementSlot.Media, page)
}

/** A continuous corner approaches the straight edge more gradually than a circular arc. */
private class SmoothRectangle(private val radius: Dp) : Shape {
    override fun createOutline(size: Size, layoutDirection: LayoutDirection, density: Density): Outline {
        val (w, h) = size
        val r = with(density) { radius.toPx() }.coerceAtMost(size.minDimension / 2f)
        // Control points close to the corner give the cubic a flatter start than a quarter circle.
        val k = r * .25f
        return Outline.Generic(Path().apply {
            moveTo(r, 0f)
            lineTo(w - r, 0f)
            cubicTo(w - k, 0f, w, k, w, r)
            lineTo(w, h - r)
            cubicTo(w, h - k, w - k, h, w - r, h)
            lineTo(r, h)
            cubicTo(k, h, 0f, h - k, 0f, h - r)
            lineTo(0f, r)
            cubicTo(0f, k, k, 0f, r, 0f)
            close()
        })
    }
}

internal fun mistStyle(c: ColorScheme, translucentComposer: Boolean): AiElementStyle {
    val rim = BorderStroke(1.dp, Brush.linearGradient(listOf(
        c.surfaceBright, c.outlineVariant.copy(alpha = .65f), c.primary.copy(alpha = .26f),
    )))
    val sheet = AiSurfaceStyle(
        c.surfaceContainerLow, c.onSurface, SmoothRectangle(30.dp), c.primary, c.onSurfaceVariant,
        border = rim, shadowElevation = 2.dp,
    )
    val floating = sheet.copy(
        containerColor = c.surfaceContainerLowest.copy(alpha = if (translucentComposer) .94f else 1f),
        shape = SmoothRectangle(36.dp), shadowElevation = 5.dp,
    )
    val small = sheet.copy(shape = SmoothRectangle(22.dp), shadowElevation = 1.dp)
    return AiElementStyles.Plain
        .withConversation(AiSpacing.turn, TextStyle(fontSize = 16.sp, lineHeight = 23.sp, letterSpacing = 0.sp))
        .withSurface(AiElementSlot.UserBubble, AiSurfaceStyle(c.secondaryContainer, c.onSecondaryContainer, SmoothRectangle(26.dp)))
        .withSurface(AiElementSlot.Composer, floating)
        .withSurface(AiElementSlot.Hero, sheet.copy(containerColor = c.primaryContainer, contentColor = c.onPrimaryContainer))
        .withSurface(AiElementSlot.Suggestion, small)
        .withSurface(AiElementSlot.Task, sheet.copy(decorated = true))
        .withSurface(AiElementSlot.Report, sheet)
        .withSurface(AiElementSlot.Timeline, small.copy(shadowElevation = 0.dp))
        .withSurface(AiElementSlot.Tool, small)
        .withSurface(AiElementSlot.Approval, sheet.copy(containerColor = c.surfaceContainerLowest))
        .withSurface(AiElementSlot.Plan, sheet)
        .withSurface(AiElementSlot.Code, small)
        .withSurface(AiElementSlot.Form, sheet)
        .withSurface(AiElementSlot.Developer, sheet)
        .withSurface(AiElementSlot.Diagram, sheet)
        .withSurface(AiElementSlot.Generated, sheet)
        .withSurface(AiElementSlot.Media, sheet)
}

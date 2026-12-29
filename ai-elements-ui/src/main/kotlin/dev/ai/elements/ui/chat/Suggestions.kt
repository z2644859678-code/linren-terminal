package dev.ai.elements.ui.chat

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.material3.ExperimentalMaterial3ExpressiveApi
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialShapes
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.minimumInteractiveComponentSize
import androidx.compose.material3.toShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.material3.contentColorFor
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import dev.ai.elements.core.model.Suggestion
import dev.ai.elements.ui.icons.AiIcons
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiSpacing
import dev.ai.elements.ui.theme.AiSurfaceStyle
import dev.ai.elements.ui.theme.LocalAiElementStyle

/**
 * Optional leading icon for a suggested prompt. The host supplies meaning and the label
 * still describes the entire action. No icon is inferred from prompt text.
 */
val LocalSuggestionIcon = staticCompositionLocalOf<((Suggestion) -> ImageVector?)?> { null }

/** Prompt suggestion chips (AI Elements `<Suggestions>`), wrapping across lines. */
@Composable
fun Suggestions(
    suggestions: List<Suggestion>,
    onSelect: (Suggestion) -> Unit,
    modifier: Modifier = Modifier,
) {
    val style = LocalAiElementStyle.current[AiElementSlot.Suggestion]
    val icon = LocalSuggestionIcon.current
    val container = style?.containerColor ?: MaterialTheme.colorScheme.surfaceContainerHigh
    FlowRow(
        modifier = modifier,
        horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.CenterHorizontally),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        suggestions.forEach { suggestion ->
            Surface(
                onClick = { onSelect(suggestion) },
                color = container,
                contentColor = style?.contentColor ?: contentColorFor(container),
                shape = style?.shape ?: MaterialTheme.shapes.large,
                border = style?.border,
                shadowElevation = style?.shadowElevation ?: 0.dp,
                modifier = Modifier.minimumInteractiveComponentSize().testTag("suggestion"),
            ) {
                Row(
                    Modifier.padding(horizontal = AiSpacing.l, vertical = AiSpacing.m),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(AiSpacing.s),
                ) {
                    icon?.invoke(suggestion)?.let {
                        Icon(it, null, Modifier.size(18.dp), tint = style?.accentColor ?: MaterialTheme.colorScheme.onSurface)
                    }
                    Text(suggestion.label, style = MaterialTheme.typography.labelLarge)
                }
            }
        }
    }
}

/**
 * Empty-conversation hero: a slowly turning expressive shape, a greeting and
 * suggestions. Pass `showHero = false` on short windows (phone landscape).
 */
@OptIn(ExperimentalMaterial3ExpressiveApi::class)
@Composable
fun ChatEmptyState(
    title: String,
    /** A line under the title; `null` for none. */
    subtitle: String? = null,
    suggestions: List<Suggestion>,
    onSelect: (Suggestion) -> Unit,
    modifier: Modifier = Modifier,
    showHero: Boolean = true,
) {
    val scheme = MaterialTheme.colorScheme
    val hero = LocalAiElementStyle.current[AiElementSlot.Hero]
    val panel = LocalAiElementStyle.current[AiElementSlot.Suggestion]
    Column(
        modifier = modifier.widthIn(max = 640.dp).padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        if (showHero && hero != null) {
            StyledHero(hero)
        } else if (showHero) Box(contentAlignment = Alignment.Center) {
            val angle by rememberInfiniteTransition(label = "hero").animateFloat(
                0f, 360f, infiniteRepeatable(tween(20000, easing = LinearEasing)), label = "hero-rotation",
            )
            Box(
                Modifier
                    .size(96.dp)
                    .graphicsLayer { rotationZ = angle }
                    .clip(MaterialShapes.Cookie9Sided.toShape())
                    .background(Brush.linearGradient(listOf(scheme.primary, scheme.tertiary))),
            )
            Icon(AiIcons.AutoAwesome, null, Modifier.size(40.dp), scheme.onPrimary)
        }
        val headline = MaterialTheme.typography.headlineMedium
        Text(
            title,
            style = if (hero == null) headline else headline.copy(fontWeight = FontWeight.SemiBold),
            textAlign = TextAlign.Center,
        )
        if (!subtitle.isNullOrBlank()) Text(
            subtitle,
            style = MaterialTheme.typography.bodyMedium,
            color = scheme.onSurfaceVariant,
            textAlign = TextAlign.Center,
        )
        if (showHero && panel != null && LocalSuggestionIcon.current != null && suggestions.isNotEmpty()) {
            PromptTiles(suggestions, onSelect, panel)
        } else {
            Suggestions(suggestions, onSelect, Modifier.padding(top = AiSpacing.s))
        }
    }
}

/** Keep the decorative gradient away from the icon's solid contrast pair. */
@Composable
private fun StyledHero(style: AiSurfaceStyle) {
    Box(Modifier.size(if (style.decorated) 108.dp else 68.dp), contentAlignment = Alignment.Center) {
        if (style.decorated) {
            Canvas(Modifier.matchParentSize()) {
                val unit = size.minDimension
                val petal = Brush.linearGradient(
                    listOf(style.accentColor.copy(alpha = .88f), style.containerColor.copy(alpha = .18f)),
                    start = Offset(unit * .34f, 0f), end = center,
                )
                repeat(8) { i ->
                    rotate(i * 45f) {
                        drawOval(petal, Offset(unit * .30f, unit * .02f), Size(unit * .48f, unit * .70f))
                    }
                }
            }
        }
        Box(
            Modifier.size(if (style.decorated) 64.dp else 56.dp)
                .clip(if (style.decorated) CircleShape else style.shape)
                .background(style.containerColor),
            contentAlignment = Alignment.Center,
        ) { Icon(AiIcons.AutoAwesome, null, Modifier.size(32.dp), tint = style.contentColor) }
    }
}

@Composable
private fun PromptTiles(suggestions: List<Suggestion>, onSelect: (Suggestion) -> Unit, style: AiSurfaceStyle) {
    val icon = LocalSuggestionIcon.current
    val colors = MaterialTheme.colorScheme
    BoxWithConstraints(Modifier.fillMaxWidth().padding(top = AiSpacing.s)) {
        val columns = if (style.decorated && maxWidth >= 312.dp && LocalDensity.current.fontScale <= 1.3f) 2 else 1
        Column(verticalArrangement = Arrangement.spacedBy(AiSpacing.m)) {
            suggestions.chunked(columns).forEachIndexed { row, group ->
                Row(
                    Modifier.fillMaxWidth().height(IntrinsicSize.Min),
                    horizontalArrangement = Arrangement.spacedBy(AiSpacing.m),
                ) {
                    group.forEachIndexed { column, item ->
                        val symbol = icon?.invoke(item)
                        Surface(
                            onClick = { onSelect(item) },
                            shape = style.shape, color = style.containerColor, contentColor = style.contentColor,
                            border = style.border, shadowElevation = style.shadowElevation,
                            modifier = Modifier.weight(1f).fillMaxHeight().minimumInteractiveComponentSize().testTag("suggestion"),
                        ) {
                            if (columns == 2) {
                                Column(Modifier.padding(AiSpacing.m), verticalArrangement = Arrangement.spacedBy(AiSpacing.s)) {
                                    if (symbol != null) {
                                        val (base, tint) = when ((row * columns + column) % 3) {
                                            0 -> colors.primaryContainer to colors.onPrimaryContainer
                                            1 -> colors.tertiaryContainer to colors.onTertiaryContainer
                                            else -> colors.secondaryContainer to colors.onSecondaryContainer
                                        }
                                        Box(Modifier.size(32.dp).clip(CircleShape).background(base), contentAlignment = Alignment.Center) {
                                            Icon(symbol, null, Modifier.size(18.dp), tint = tint)
                                        }
                                    }
                                    Text(item.label, style = MaterialTheme.typography.titleSmall)
                                }
                            } else {
                                Row(
                                    Modifier.padding(AiSpacing.l), horizontalArrangement = Arrangement.spacedBy(AiSpacing.m),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    if (symbol != null) Icon(symbol, null, Modifier.size(20.dp), tint = style.accentColor)
                                    Text(item.label, style = MaterialTheme.typography.titleSmall)
                                }
                            }
                        }
                    }
                    if (group.size != columns) Spacer(Modifier.weight(1f))
                }
            }
        }
    }
}

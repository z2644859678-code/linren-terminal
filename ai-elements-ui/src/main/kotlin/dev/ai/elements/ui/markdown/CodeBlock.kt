package dev.ai.elements.ui.markdown

import dev.ai.elements.ui.icons.AiIcons
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.contentColorFor
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.ai.elements.ui.R
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiSize
import dev.ai.elements.ui.theme.AiType
import dev.ai.elements.ui.theme.LocalAiElementStyle
import dev.ai.elements.ui.theme.compactIconButton
import dev.ai.elements.ui.theme.fadingHorizontalScroll
import dev.ai.elements.ui.theme.isDark
import dev.snipme.highlights.Highlights
import dev.snipme.highlights.model.BoldHighlight
import dev.snipme.highlights.model.ColorHighlight
import dev.snipme.highlights.model.SyntaxLanguage
import dev.snipme.highlights.model.SyntaxThemes
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

/**
 * A code block with a language label, copy action and syntax highlighting
 * (computed off the main thread). Long lines scroll horizontally.
 */
@Composable
fun CodeBlock(
    code: String,
    language: String?,
    modifier: Modifier = Modifier,
) {
    CodeBlockContent(code, language, modifier, null, null)
}

/**
 * A source view with optional numbering, wrapping and explicit line decorations. [actions] adds
 * controls before Copy, e.g. a toggle that updates [CodeBlockOptions.wrap]. Diff markers and line
 * numbers never become part of the source or clipboard. Marks use one-based source positions.
 */
@Composable
fun CodeBlock(
    code: String,
    language: String?,
    options: CodeBlockOptions,
    modifier: Modifier = Modifier,
    actions: (@Composable RowScope.() -> Unit)? = null,
) {
    CodeBlockContent(code, language, modifier, options, actions)
}

@Suppress("DEPRECATION") // LocalClipboardManager: the replacement needs ClipEntry plumbing for plain text.
@Composable
private fun CodeBlockContent(
    code: String,
    language: String?,
    modifier: Modifier,
    options: CodeBlockOptions?,
    actions: (@Composable RowScope.() -> Unit)?,
) {
    val clipboard = LocalClipboardManager.current
    var copied by remember { mutableStateOf(false) }
    LaunchedEffect(copied) {
        if (copied) { delay(1500); copied = false }
    }
    val style = LocalAiElementStyle.current[AiElementSlot.Code]
    val background = style?.containerColor ?: MaterialTheme.colorScheme.surfaceContainerHighest
    val dark = if (style == null) MaterialTheme.isDark else background.luminance() < 0.5f
    val raw = remember(code) { AnnotatedString(code) }
    val highlighted by produceState(raw, code, language, dark) {
        value = withContext(Dispatchers.Default) { highlight(code, language, dark) }
    }
    // produceState retains its previous value while a replacement is being highlighted.
    val source = if (highlighted.text == code) highlighted else raw
    val compact = options?.compact == true

    Surface(
        color = background,
        contentColor = style?.contentColor ?: contentColorFor(background),
        shape = style?.shape ?: MaterialTheme.shapes.medium,
        border = style?.border,
        shadowElevation = style?.shadowElevation ?: 0.dp,
        modifier = modifier.fillMaxWidth().padding(vertical = 4.dp),
    ) {
        Column {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.fillMaxWidth().padding(start = if (compact) 10.dp else 14.dp, end = 2.dp),
            ) {
                if (style?.decorated == true) {
                    Icon(AiIcons.Code, null, Modifier.padding(end = 8.dp).size(18.dp), tint = style.accentColor)
                }
                Text(
                    text = options?.title?.takeIf { it.isNotBlank() } ?: language?.takeIf { it.isNotBlank() } ?: "text",
                    style = MaterialTheme.typography.labelMedium,
                    color = style?.supportingColor ?: MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.weight(1f),
                    maxLines = if (options == null) Int.MAX_VALUE else 1,
                    overflow = if (options == null) TextOverflow.Clip else TextOverflow.Ellipsis,
                )
                if (actions != null) {
                    Row(
                        modifier = Modifier.weight(1f).fadingHorizontalScroll(),
                        horizontalArrangement = Arrangement.End,
                        verticalAlignment = Alignment.CenterVertically,
                        content = actions,
                    )
                }
                val copiedLabel = stringResource(R.string.ai_code_copied)
                val button = if (options == null) Modifier else Modifier.testTag("code-copy").semantics {
                    liveRegion = LiveRegionMode.Polite
                    if (copied) stateDescription = copiedLabel
                }
                IconButton(
                    onClick = {
                        clipboard.setText(AnnotatedString(code))
                        copied = true
                    },
                    modifier = button.compactIconButton(),
                ) {
                    Icon(
                        if (copied) AiIcons.Check else AiIcons.ContentCopy,
                        contentDescription = stringResource(R.string.ai_copy_code),
                        modifier = Modifier.size(18.dp),
                        tint = style?.accentColor ?: MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            if (style?.decorated == true) {
                HorizontalDivider(Modifier.padding(bottom = if (compact) 8.dp else 12.dp), color = style.supportingColor.copy(alpha = 0.16f))
            }
            if (options != null) {
                CodeLinesView(
                    source, options,
                    foreground = style?.contentColor ?: MaterialTheme.colorScheme.onSurface,
                    supporting = style?.supportingColor ?: MaterialTheme.colorScheme.onSurfaceVariant,
                    accent = style?.accentColor ?: MaterialTheme.colorScheme.primary,
                    dark = dark,
                )
            } else SelectionContainer {
                Text(
                    text = source,
                    style = AiType.code,
                    color = style?.contentColor ?: MaterialTheme.colorScheme.onSurface,
                    softWrap = false,
                    modifier = Modifier
                        .fadingHorizontalScroll()
                        .padding(start = 14.dp, end = 14.dp, bottom = 12.dp),
                )
            }
        }
    }
}

private fun highlight(code: String, language: String?, dark: Boolean): AnnotatedString {
    val syntax = language?.let { SyntaxLanguage.getByName(it.lowercase()) } ?: return AnnotatedString(code)
    val highlights = runCatching {
        Highlights.Builder()
            .code(code)
            .theme(SyntaxThemes.default(darkMode = dark))
            .language(syntax)
            .build()
            .getHighlights()
    }.getOrElse { return AnnotatedString(code) }
    return buildAnnotatedString {
        append(code)
        highlights.forEach {
            val style = when (it) {
                is ColorHighlight -> SpanStyle(color = Color(it.rgb).copy(alpha = 1f))
                is BoldHighlight -> SpanStyle(fontWeight = FontWeight.Bold)
            }
            val end = it.location.end.coerceAtMost(code.length)
            if (it.location.start < end) addStyle(style, it.location.start, end)
        }
    }
}

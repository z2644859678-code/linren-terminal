package dev.ai.elements.ui.markdown

import android.graphics.Paint
import android.graphics.Typeface
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.ai.elements.ui.R
import dev.ai.elements.ui.theme.AiType
import dev.ai.elements.ui.theme.fadingHorizontalScroll

/**
 * Keep source in a single selectable Text. A separately painted gutter and line backgrounds
 * follow its actual line layout, including soft wraps and blank lines. Only the source scrolls.
 */
@Composable
internal fun CodeLinesView(
    text: AnnotatedString,
    options: CodeBlockOptions,
    foreground: Color,
    supporting: Color,
    accent: Color,
    dark: Boolean,
) {
    val lines = remember(text.text, options) { CodeLines(text.text, options) }
    val description = lineDescription(lines, options.lineNumbers)
    val density = LocalDensity.current
    val paint = remember(density, options.compact) {
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            typeface = Typeface.MONOSPACE
            textAlign = Paint.Align.RIGHT
            textSize = with(density) { (if (options.compact) 11.sp else 12.sp).toPx() }
        }
    }
    val horizontal = if (options.compact) 10.dp else 14.dp
    val numberWidth = if (options.lineNumbers && lines.size > 0) {
        with(density) { paint.measureText(lines.number(lines.size - 1).toString()).toDp() }
    } else 0.dp
    val gutter = horizontal + numberWidth + (if (options.lineNumbers) 10.dp else 0.dp) +
        (if (lines.hasMarks) with(density) { paint.measureText("+").toDp() } + 8.dp else 0.dp)
    // Changing only a mark or the starting number need not cause Text to measure again.
    val layout = remember(text.text) { mutableStateOf<TextLayoutResult?>(null) }
    val codeStyle = AiType.code.copy(textDirection = TextDirection.Ltr)
    val syntax = if (options.compact) codeStyle.copy(fontSize = 12.sp, lineHeight = 17.sp) else codeStyle
    // Code and its gutter stay together in RTL layouts. Header controls inherit the app's direction.
    CompositionLocalProvider(LocalLayoutDirection provides LayoutDirection.Ltr) {
        Box(
            Modifier.fillMaxWidth().padding(bottom = if (options.compact) 8.dp else 12.dp)
                .testTag("code-rendering")
                .drawBehind {
                    val result = layout.value
                    if (result != null && lines.size > 0 && (options.lineNumbers || lines.hasMarks)) {
                        val numberRight = if (options.lineNumbers) (horizontal + numberWidth).toPx() else null
                        drawLines(result, lines, paint, numberRight, gutter.toPx() - 8.dp.toPx(), supporting, accent, dark)
                    }
                },
        ) {
            SelectionContainer(Modifier.padding(start = gutter)) {
                val scroll = if (options.wrap) Modifier else Modifier.fadingHorizontalScroll()
                Text(
                    text, color = foreground, style = syntax, softWrap = options.wrap,
                    onTextLayout = { layout.value = it },
                    modifier = scroll.padding(end = horizontal).testTag("code-source")
                        .semantics { if (description.isNotEmpty()) stateDescription = description },
                )
            }
        }
    }
}

@Composable
private fun lineDescription(lines: CodeLines, numbered: Boolean): String {
    if (lines.size == 0) return ""
    val descriptions = mutableListOf<String>()
    if (numbered) descriptions += stringResource(R.string.ai_code_start_line, lines.number(0))
    val marks = remember(lines) {
        listOf(
            R.string.ai_code_highlighted to lines.ranges(CodeMark.HIGHLIGHT),
            R.string.ai_code_added to lines.ranges(CodeMark.ADD),
            R.string.ai_code_removed to lines.ranges(CodeMark.REMOVE),
        )
    }
    for ((label, range) in marks) {
        if (range.isNotEmpty()) descriptions += stringResource(label, range)
    }
    return descriptions.joinToString(". ")
}

private fun DrawScope.drawLines(
    layout: TextLayoutResult,
    lines: CodeLines,
    paint: Paint,
    numberRight: Float?,
    markerRight: Float,
    supporting: Color,
    accent: Color,
    dark: Boolean,
) {
    val canvas = drawContext.canvas.nativeCanvas
    val clip = canvas.clipBounds
    val first = lines.indexAt(layout.getLineStart(layout.getLineForVerticalPosition(clip.top.toFloat())))
    val last = lines.indexAt(layout.getLineStart(layout.getLineForVerticalPosition(clip.bottom.toFloat())))
    var visual = layout.getLineForOffset(lines.offset(first))
    val added = if (dark) Color(0xFF81DFAD) else Color(0xFF125A37)
    val removed = if (dark) Color(0xFFFFAFA8) else Color(0xFFA12A2D)
    for (index in first..last) {
        val baseline = layout.getLineBaseline(visual)
        val top = layout.getLineTop(visual)
        val next = if (index + 1 < lines.size) {
            layout.getLineForOffset(lines.offset(index + 1))
        } else {
            // A final newline belongs to the preceding line. Leave the empty trailing row clear.
            layout.getLineForOffset(layout.layoutInput.text.length - 1) + 1
        }
        val mark = lines.mark(index)
        if (mark != CodeMark.PLAIN) {
            val (color, symbol) = when (mark) {
                CodeMark.ADD -> added to "+"
                CodeMark.REMOVE -> removed to "−"
                else -> accent to "•"
            }
            val bottom = layout.getLineBottom(next - 1)
            drawRect(color.copy(alpha = if (dark) 0.15f else 0.09f), Offset(0f, top), Size(size.width, bottom - top))
            paint.color = color.toArgb()
            canvas.drawText(symbol, markerRight, baseline, paint)
        }
        if (numberRight != null) {
            paint.color = supporting.toArgb()
            canvas.drawText(lines.number(index).toString(), numberRight, baseline, paint)
        }
        visual = next
    }
}

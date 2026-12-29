package dev.ai.elements.ui.chat

import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import org.intellij.markdown.MarkdownElementTypes
import org.intellij.markdown.MarkdownTokenTypes
import org.intellij.markdown.flavours.gfm.GFMFlavourDescriptor
import org.intellij.markdown.parser.MarkdownParser
import org.intellij.markdown.parser.CancellationToken

/** Inert typography only: never ask the live chat renderers to interpret saved content. */
internal fun historyText(source: String, checkActive: () -> Unit = {}): AnnotatedString {
    if (source.length > 32_768 || source.none { it in "*_`-+" }) return AnnotatedString(source)
    val parser = MarkdownParser(GFMFlavourDescriptor(), false, object : CancellationToken {
        override fun checkCancelled() = checkActive()
    })
    val tree = parser.buildMarkdownTreeFromString(source as CharSequence)
    return buildAnnotatedString {
        var cursor = 0
        val pending = ArrayDeque(listOf(tree))
        while (pending.isNotEmpty()) {
            val node = pending.removeLast()
            if (node.startOffset < cursor) continue
            val type = node.type
            if (type != MarkdownElementTypes.STRONG && type != MarkdownElementTypes.CODE_SPAN &&
                type != MarkdownTokenTypes.LIST_BULLET) {
                for (i in node.children.indices.reversed()) pending.addLast(node.children[i])
                continue
            }
            val text = source.substring(node.startOffset, node.endOffset)
            append(source.substring(cursor, node.startOffset))
            when (type) {
                MarkdownTokenTypes.LIST_BULLET -> append("• " + text.drop(1).trimStart())
                MarkdownElementTypes.STRONG -> withStyle(SpanStyle(fontWeight = FontWeight.Bold)) {
                    append(if (text.length > 4) text.substring(2, text.length - 2) else text)
                }
                else -> withStyle(SpanStyle(fontFamily = FontFamily.Monospace)) {
                    val ticks = text.takeWhile { it == '`' }.length
                    append(if (text.length > ticks * 2) text.substring(ticks, text.length - ticks) else text)
                }
            }
            cursor = node.endOffset
        }
        append(source.substring(cursor))
    }
}

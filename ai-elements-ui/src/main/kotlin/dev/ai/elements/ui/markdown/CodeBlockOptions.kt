package dev.ai.elements.ui.markdown

/**
 * Presentation only. [startLine] is the first displayed number. The inclusive line ranges always
 * address the supplied source starting at 1. Ranges beyond the current text are clipped, so they
 * can be supplied while it streams. Removed lines take precedence over added lines, and both over
 * plain highlights. Replace the lists instead of mutating them after passing them to Compose.
 *
 * A diff is supplied as source plus explicit markings. The caller decides which text is part of
 * the source. Copying includes that text verbatim and omits the gutter.
 */
data class CodeBlockOptions(
    val title: String? = null,
    val wrap: Boolean = false,
    val lineNumbers: Boolean = false,
    val startLine: Int = 1,
    val highlightedLines: List<IntRange> = emptyList(),
    val addedLines: List<IntRange> = emptyList(),
    val removedLines: List<IntRange> = emptyList(),
    val compact: Boolean = false,
) {
    init {
        require(startLine > 0) { "The first displayed line must be positive" }
        for (ranges in listOf(highlightedLines, addedLines, removedLines)) {
            require(ranges.all { it.first > 0 && !it.isEmpty() }) { "Use non-empty one-based line ranges" }
        }
    }
}

internal enum class CodeMark { PLAIN, HIGHLIGHT, ADD, REMOVE }

/** Source offsets remain independent of visual wrapping and syntax spans. */
internal class CodeLines(code: String, private val options: CodeBlockOptions) {
    private val offsets = IntArray(code.count { it == '\n' } + if (code.endsWith('\n') || code.isEmpty()) 0 else 1)
    private val marks = Array(offsets.size) { CodeMark.PLAIN }
    val size get() = offsets.size
    val hasMarks: Boolean

    init {
        var line = 1
        for (i in code.indices) {
            if (code[i] == '\n' && i < code.lastIndex) offsets[line++] = i + 1
        }
        mark(options.highlightedLines, CodeMark.HIGHLIGHT)
        mark(options.addedLines, CodeMark.ADD)
        mark(options.removedLines, CodeMark.REMOVE)
        hasMarks = marks.any { it != CodeMark.PLAIN }
    }

    fun offset(index: Int): Int = offsets[index]
    fun number(index: Int): Long = options.startLine.toLong() + index
    fun mark(index: Int): CodeMark = marks[index]

    /** Index of the source line containing the given character offset, or -1 for empty input. */
    fun indexAt(offset: Int): Int {
        val found = offsets.binarySearch(offset)
        return if (found >= 0) found else -found - 2
    }

    // A difference array handles overlapping ranges in O(source lines + ranges).
    private fun mark(ranges: List<IntRange>, kind: CodeMark) {
        if (ranges.isEmpty()) return
        val changes = IntArray(size + 1)
        for (range in ranges) {
            if (range.first > size) continue
            changes[range.first - 1]++
            changes[minOf(range.last, size)]--
        }
        var depth = 0
        for (i in marks.indices) {
            depth += changes[i]
            if (depth > 0) marks[i] = kind
        }
    }

    /** Compact consecutive lines into ranges for screen readers. */
    fun ranges(kind: CodeMark): String = buildString {
        var i = 0
        while (i < size) {
            if (marks[i] == kind) {
                val first = i
                while (i + 1 < size && marks[i + 1] == kind) i++
                if (isNotEmpty()) append(", ")
                append(number(first))
                if (i > first) append("–").append(number(i))
            }
            i++
        }
    }
}

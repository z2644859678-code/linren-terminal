package dev.ai.elements.ui.markdown

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class CodeLinesTest {
    @Test fun offsetsCountInteriorBlankLinesAndDoNotInventATrailingLine() {
        val lines = CodeLines("π\r\n\nβ\n", CodeBlockOptions(startLine = Int.MAX_VALUE))
        assertEquals(3, lines.size)
        assertEquals(listOf(0, 3, 4), (0 until lines.size).map(lines::offset))
        assertEquals(0, lines.indexAt(2))
        assertEquals(1, lines.indexAt(3))
        assertEquals(2, lines.indexAt(6))
        assertEquals(Int.MAX_VALUE.toLong() + 2, lines.number(2))
        assertEquals(0, CodeLines("", CodeBlockOptions()).size)
        assertEquals(2, CodeLines("\n\n", CodeBlockOptions()).size)
    }

    @Test fun clipsAndMergesRangesWithExplicitDiffPrecedence() {
        val lines = CodeLines(
            "a\nb\nc\nd\ne\nf",
            CodeBlockOptions(
                startLine = 10,
                highlightedLines = listOf(1..3, 2..4, 6..Int.MAX_VALUE),
                addedLines = listOf(2..3, 3..4),
                removedLines = listOf(4..4, 30..45),
            ),
        )
        assertEquals("10, 15", lines.ranges(CodeMark.HIGHLIGHT))
        assertEquals("11–12", lines.ranges(CodeMark.ADD))
        assertEquals("13", lines.ranges(CodeMark.REMOVE))
        assertEquals(CodeMark.PLAIN, lines.mark(4))
    }

    @Test fun largeOverlappingRangesUseSourcePositionsRatherThanExpandingIntervals() {
        val options = CodeBlockOptions(highlightedLines = List(20_000) { 1..Int.MAX_VALUE })
        val lines = CodeLines("x\n".repeat(20_000), options)
        assertEquals("1–20000", lines.ranges(CodeMark.HIGHLIGHT))
        assertEquals(19_999, lines.indexAt(39_998))
    }

    @Test fun rejectsNonPositiveAndEmptyRanges() {
        assertTrue(runCatching { CodeBlockOptions(startLine = 0) }.isFailure)
        assertTrue(runCatching { CodeBlockOptions(addedLines = listOf(0..4)) }.isFailure)
        assertTrue(runCatching { CodeBlockOptions(removedLines = listOf(4..1)) }.isFailure)
    }
}

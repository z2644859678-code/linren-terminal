package dev.ai.elements.ui.chat

import org.junit.Assert.*
import org.junit.Test

class HistoryTextTest {
    @Test fun stylingIsLocalWithoutLinkActionsOrEmbeddedViews() {
        val saved = historyText("- **Result** with `code`\n![image](https://example.org/a.png)")
        assertTrue(saved.text.startsWith("• Result with code"))
        assertEquals(2, saved.spanStyles.size)
        assertTrue(saved.text.endsWith("![image](https://example.org/a.png)"))
        assertTrue(saved.getLinkAnnotations(0, saved.length).isEmpty())
    }

    @Test fun codeAndLongPayloadsStayLiteral() {
        val code = "```html\n<button>**not a control**</button>\n```"
        assertEquals(code, historyText(code).text)
        val long = "**hi**".repeat(6000)
        assertEquals(long, historyText(long).text)
    }
}

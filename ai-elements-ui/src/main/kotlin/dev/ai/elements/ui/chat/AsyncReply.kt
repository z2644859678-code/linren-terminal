package dev.ai.elements.ui.chat

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.sizeIn
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.ai.elements.core.model.SourcePart
import dev.ai.elements.ui.markdown.MarkdownContent

/**
 * A late answer in a conversation, independent of the task runtime. Supply only the user-facing
 * answer and permitted sources. The optional context distinguishes concurrent topics. Keep
 * follow-up controls in [actions] and bind [onOpen] to the immutable originating run.
 * An empty [detailsLabel] omits the built-in link when the host uses [AgentTimeline].
 */
@Composable
fun AsyncReply(
    answer: String,
    detailsLabel: String,
    onOpen: () -> Unit,
    modifier: Modifier = Modifier,
    context: String? = null,
    sources: List<SourcePart> = emptyList(),
    actions: @Composable () -> Unit = {},
) {
    Column(modifier.fillMaxWidth().padding(vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        if (!context.isNullOrBlank()) {
            Text(context, style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        if (answer.isNotBlank()) {
            SelectionContainer { MarkdownContent(answer, citations = sources) }
            if (sources.isNotEmpty()) InlineCitation(sources.distinctBy { it.url }.take(6))
        }
        FlowRow(itemVerticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            if (detailsLabel.isNotBlank()) Box(Modifier.clickable(role = Role.Button, onClick = onOpen).sizeIn(minWidth = 48.dp, minHeight = 48.dp),
                contentAlignment = Alignment.CenterStart) {
                Text(detailsLabel, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.labelMedium)
            }
            actions()
        }
    }
}

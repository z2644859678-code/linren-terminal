package dev.ai.elements.ui.chat

import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.key
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.ai.elements.ui.R
import dev.ai.elements.ui.icons.AiIcons
import dev.ai.elements.ui.theme.*

/** Host-supplied labels only. The reference ID must be unique within this draft. */
@Immutable
data class PromptReference(val id: String, val label: String)

/** Controlled reference rail. Does not resolve, store or send any data. */
@Composable
fun PromptReferences(
    items: List<PromptReference>,
    onPreview: (String) -> Unit,
    onRemove: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    if (items.isEmpty()) return
    val style = LocalAiElementStyle.current[AiElementSlot.Composer]
    Row(modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(AiSpacing.s)) {
        items.forEachIndexed { index, ref ->
            key(ref.id) {
                Surface(
                    color = style?.containerColor ?: MaterialTheme.colorScheme.secondaryContainer,
                    contentColor = style?.contentColor ?: MaterialTheme.colorScheme.onSecondaryContainer,
                    shape = MaterialTheme.shapes.medium, border = style?.border,
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Row(Modifier.heightIn(min = AiSize.touchTarget).testTag("reference-$index")
                            .clickable(role = Role.Button) { onPreview(ref.id) }
                            .padding(start = AiSpacing.m), verticalAlignment = Alignment.CenterVertically) {
                            Icon(AiIcons.Link, null, Modifier.size(16.dp))
                            Text(ref.label, Modifier.padding(start = AiSpacing.s).widthIn(max = 176.dp),
                                maxLines = 2, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.labelMedium)
                        }
                        IconButton(onClick = { onRemove(ref.id) }, modifier = Modifier.testTag("remove-reference-$index")) {
                            Icon(AiIcons.Close, stringResource(R.string.ai_dismiss) + " " + ref.label, Modifier.size(18.dp))
                        }
                    }
                }
            }
        }
    }
}

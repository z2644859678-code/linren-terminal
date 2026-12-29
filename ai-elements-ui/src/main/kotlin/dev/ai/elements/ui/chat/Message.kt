package dev.ai.elements.ui.chat

import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.LocalAiElementStyle
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.DropdownMenu
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.ExperimentalMaterial3ExpressiveApi
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import dev.ai.elements.core.chat.ToolDecision
import dev.ai.elements.core.model.DataPart
import dev.ai.elements.core.model.FilePart
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.ReasoningPart
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.SourcePart
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.model.ToolPart
import dev.ai.elements.ui.R
import dev.ai.elements.ui.icons.AiIcons
import dev.ai.elements.ui.markdown.MarkdownContent
import dev.ai.elements.ui.theme.AiSize
import dev.ai.elements.ui.theme.AiSpacing
import dev.ai.elements.ui.theme.AiType
import dev.ai.elements.ui.theme.compactIconButton

/**
 * Renders any [Message]: a bubble for the user, a full-width part list for the assistant.
 *
 * @param prompt the user prompt this reply answers (enables "Open in…").
 * @param onSelectVersion switch between reply versions (enables the branch selector).
 */
@Composable
fun MessageItem(
    message: Message,
    modifier: Modifier = Modifier,
    prompt: String? = null,
    onRegenerate: (() -> Unit)? = null,
    onToolApproval: ((toolCallId: String, approved: Boolean) -> Unit)? = null,
    onSelectVersion: ((index: Int) -> Unit)? = null,
    onToolDecision: ((toolCallId: String, decision: ToolDecision) -> Unit)? = null,
) {
    when (message.role) {
        Role.USER -> UserMessage(message, modifier)
        Role.ASSISTANT -> AssistantMessage(message, modifier, prompt, onRegenerate, onToolApproval, onSelectVersion, onToolDecision)
    }
}

/** A user message: a right-aligned bubble. */
@Composable
fun UserMessage(message: Message, modifier: Modifier = Modifier) {
    BoxWithConstraints(modifier.fillMaxWidth(), contentAlignment = Alignment.CenterEnd) {
        val bubbleMax = maxWidth * 0.85f
        if (message.text.isNotBlank()) UserBubble(message.text, Modifier.widthIn(max = bubbleMax))
    }
}

@Composable
private fun UserBubble(text: String, modifier: Modifier) {
    val style = LocalAiElementStyle.current[AiElementSlot.UserBubble]
    Surface(
        color = style?.containerColor ?: MaterialTheme.colorScheme.primaryContainer,
        contentColor = style?.contentColor ?: MaterialTheme.colorScheme.onPrimaryContainer,
        border = style?.border,
        shadowElevation = style?.shadowElevation ?: 0.dp,
        shape = style?.shape ?: RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp, bottomEnd = 6.dp, bottomStart = 20.dp),
        modifier = modifier.testTag("user-message"),
    ) {
        SelectionContainer {
            Text(
                text,
                style = AiType.body,
                modifier = if (style?.decorated == true) Modifier.padding(horizontal = AiSpacing.l, vertical = AiSpacing.m)
                else Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
            )
        }
    }
}

/** A whole assistant message in one composable (for non-virtualized lists); [Conversation] renders replies block by block instead. */
@Composable
fun AssistantMessage(
    message: Message,
    modifier: Modifier = Modifier,
    prompt: String? = null,
    onRegenerate: (() -> Unit)? = null,
    onToolApproval: ((toolCallId: String, approved: Boolean) -> Unit)? = null,
    onSelectVersion: ((index: Int) -> Unit)? = null,
    onToolDecision: ((toolCallId: String, decision: ToolDecision) -> Unit)? = null,
) {
    val streaming = message.isStreaming
    val sources = message.parts.filterIsInstance<SourcePart>()
    // Full width, as in the conversation: no avatar column.
    Row(modifier.fillMaxWidth().testTag("assistant-message")) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(AiSpacing.s)) {
            message.parts.forEach { part ->
                when (part) {
                    is TextPart -> if (part.text.isNotBlank()) MarkdownContent(message.citedText(part, sources), citations = sources, streaming = part.isStreaming)
                    is ReasoningPart -> Reasoning(part)
                    is ToolPart -> ToolPartView(part, onToolApproval = onToolApproval, onToolDecision = onToolDecision)
                    is DataPart -> DataPartView(part)
                    is SourcePart, is FilePart -> Unit
                }
            }
            Sources(sources)
            if (!streaming && message.parts.isNotEmpty()) MessageActions(message, prompt, onRegenerate, onSelectVersion)
        }
    }
}

@Suppress("DEPRECATION")
@OptIn(ExperimentalMaterial3ExpressiveApi::class, ExperimentalLayoutApi::class)
@Composable
internal fun MessageActions(
    message: Message,
    prompt: String?,
    onRegenerate: (() -> Unit)?,
    onSelectVersion: ((Int) -> Unit)?,
) {
    val clipboard = LocalClipboardManager.current
    FlowRow(horizontalArrangement = Arrangement.spacedBy(4.dp), itemVerticalAlignment = Alignment.CenterVertically) {
        if (onSelectVersion != null) BranchSelector(message.versionIndex, message.versions.size, onSelectVersion)
        if (message.text.isNotBlank()) IconButton(
            onClick = { clipboard.setText(AnnotatedString(message.text)) },
            shapes = IconButtonDefaults.shapes(),
            modifier = Modifier.compactIconButton(),
        ) { Icon(AiIcons.ContentCopy, stringResource(R.string.ai_copy), Modifier.size(AiSize.compactIcon)) }
        if (onRegenerate != null) {
            IconButton(
                onClick = onRegenerate,
                shapes = IconButtonDefaults.shapes(),
                modifier = Modifier.compactIconButton().testTag("regenerate"),
            ) { Icon(AiIcons.Refresh, stringResource(R.string.ai_regenerate), Modifier.size(AiSize.compactIcon)) }
        }
        if (!prompt.isNullOrBlank()) {
            var more by remember { mutableStateOf(false) }
            Box {
                IconButton(
                    onClick = { more = true },
                    shapes = IconButtonDefaults.shapes(),
                    modifier = Modifier.compactIconButton().testTag("message-more"),
                ) { Icon(AiIcons.MoreHoriz, stringResource(R.string.ai_more_actions), Modifier.size(AiSize.compactIcon)) }
                DropdownMenu(expanded = more, onDismissRequest = { more = false }) {
                    OpenInMenuItems(prompt, DefaultOpenInTargets, onDone = { more = false })
                }
            }
        }
        message.usage?.takeIf { it.totalTokens > 0 }?.let { ContextUsage(it, Modifier.padding(start = 4.dp)) }
    }
}

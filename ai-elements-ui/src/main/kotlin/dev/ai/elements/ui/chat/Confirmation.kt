package dev.ai.elements.ui.chat

import dev.ai.elements.ui.icons.AiIcons
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3ExpressiveApi
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.text.font.FontFamily
import dev.ai.elements.core.chat.ToolDecision
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.ai.elements.ui.R
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.AiSize
import dev.ai.elements.ui.theme.AiSpacing
import dev.ai.elements.ui.theme.LocalAiElementStyle

/** Richer approval answers for the tool calls below (see [Conversation]'s `onToolDecision`). */
internal val LocalToolDecision = staticCompositionLocalOf<((toolCallId: String, decision: ToolDecision) -> Unit)?> { null }

/**
 * Human-in-the-loop approval (AI Elements `<Confirmation>`): what the agent
 * wants to do, with approve / deny actions. Null callbacks render read-only.
 * With [onDecide] the user can also deny with a reason or edit the call's
 * JSON [input] before approving (AG-UI approve-with-edits, AI SDK `reason`); pass a null [input]
 * or `withReason = false` where the backend cannot carry them.
 */
@OptIn(ExperimentalMaterial3ExpressiveApi::class)
@Composable
fun Confirmation(
    title: String,
    description: String,
    onApprove: (() -> Unit)?,
    onDeny: (() -> Unit)?,
    modifier: Modifier = Modifier,
    input: String? = null,
    onDecide: ((ToolDecision) -> Unit)? = null,
    withReason: Boolean = true,
) {
    val style = LocalAiElementStyle.current[AiElementSlot.Approval]
    Surface(
        color = style?.containerColor ?: MaterialTheme.colorScheme.surfaceContainerHighest,
        contentColor = style?.contentColor ?: MaterialTheme.colorScheme.onSurface,
        shape = style?.shape ?: MaterialTheme.shapes.medium,
        border = style?.border,
        shadowElevation = style?.shadowElevation ?: 0.dp,
        modifier = modifier.fillMaxWidth(),
    ) {
        ConfirmationContent(title, description, onApprove, onDeny, Modifier.padding(16.dp), input, onDecide, withReason)
    }
}

/** [Confirmation] without its container, for a host that already is one (the tool call's card). */
@OptIn(ExperimentalMaterial3ExpressiveApi::class)
@Composable
internal fun ConfirmationContent(
    title: String,
    description: String,
    onApprove: (() -> Unit)?,
    onDeny: (() -> Unit)?,
    modifier: Modifier = Modifier,
    input: String? = null,
    onDecide: ((ToolDecision) -> Unit)? = null,
    withReason: Boolean = true,
) {
    var mode by rememberSaveable { mutableStateOf(DecisionMode.NONE) }
    var reason by rememberSaveable { mutableStateOf("") }
    var edited by rememberSaveable(input) { mutableStateOf(input.orEmpty().ifBlank { "{}" }) }
    val editedJson = remember(edited) { runCatching { Json.parseToJsonElement(edited) as? JsonObject }.getOrNull() }
    val style = LocalAiElementStyle.current[AiElementSlot.Approval]
    val decorated = style?.decorated == true
    val hand = MaterialTheme.colorScheme.tertiary
    // The hand in the accent colour marks it as waiting on the user.
    Column(modifier.fillMaxWidth().testTag("confirmation"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(AiSpacing.s), verticalAlignment = Alignment.CenterVertically) {
            val badge = if (style?.decorated == true) {
                Modifier.background(hand.copy(alpha = 0.10f), style.shape).padding(7.dp)
            } else Modifier
            Icon(AiIcons.PanTool, null, badge.size(AiSize.compactIcon), hand)
            Column(Modifier.weight(1f)) {
                Text(title, style = if (decorated) MaterialTheme.typography.titleMedium else MaterialTheme.typography.titleSmall)
                Text(
                    description,
                    style = MaterialTheme.typography.bodySmall,
                    color = style?.supportingColor ?: LocalContentColor.current,
                    maxLines = 3, overflow = TextOverflow.Ellipsis,
                )
            }
        }
        when {
            onDecide == null -> Unit
            mode == DecisionMode.REASON -> {
                OutlinedTextField(
                    value = reason, onValueChange = { reason = it },
                    label = { Text(stringResource(R.string.ai_deny_reason)) },
                    modifier = Modifier.fillMaxWidth().testTag("deny-reason"),
                )
                ApprovalActions(wrap = style != null) {
                    TextButton(onClick = { mode = DecisionMode.NONE }) { Text(stringResource(R.string.ai_cancel)) }
                    Button(onClick = { onDecide(ToolDecision(false, reason = reason.trim().ifEmpty { null })) }, modifier = Modifier.testTag("deny-with-reason-send")) {
                        Text(stringResource(R.string.ai_deny))
                    }
                }
                return@Column
            }
            mode == DecisionMode.EDIT -> {
                OutlinedTextField(
                    value = edited, onValueChange = { edited = it },
                    label = { Text(stringResource(R.string.ai_edit_arguments)) },
                    isError = editedJson == null,
                    supportingText = if (editedJson == null) { { Text(stringResource(R.string.ai_invalid_json)) } } else null,
                    textStyle = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                    modifier = Modifier.fillMaxWidth().testTag("edit-arguments"),
                )
                ApprovalActions(wrap = style != null) {
                    TextButton(onClick = { mode = DecisionMode.NONE }) { Text(stringResource(R.string.ai_cancel)) }
                    Button(
                        onClick = { editedJson?.let { onDecide(ToolDecision(true, editedInput = it)) } },
                        enabled = editedJson != null,
                        modifier = Modifier.testTag("edit-and-approve-send"),
                    ) { Text(stringResource(R.string.ai_approve)) }
                }
                return@Column
            }
            else -> Unit
        }
        // Deny and Allow are the answers; the rarer ones (always allow, edit, deny with a reason) sit
        // in a menu, so the card never shows five buttons (M3: one primary action, overflow for the rest).
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
            if (onDecide != null) {
                var more by remember { mutableStateOf(false) }
                Box {
                    IconButton(onClick = { more = true }, shapes = IconButtonDefaults.shapes(), modifier = Modifier.testTag("approval-more")) {
                        Icon(AiIcons.MoreHoriz, stringResource(R.string.ai_more_answers), tint = style?.accentColor ?: LocalContentColor.current)
                    }
                    DropdownMenu(expanded = more, onDismissRequest = { more = false }) {
                        // Allow this tool for the rest of the conversation.
                        DropdownMenuItem(
                            text = { Text(stringResource(R.string.ai_approve_always)) },
                            onClick = { more = false; onDecide(ToolDecision(true, remember = true)) },
                            modifier = Modifier.testTag("approve-always"),
                        )
                        if (input != null) DropdownMenuItem(
                            text = { Text(stringResource(R.string.ai_edit_and_approve)) },
                            onClick = { more = false; mode = DecisionMode.EDIT },
                            modifier = Modifier.testTag("edit-and-approve"),
                        )
                        if (withReason) DropdownMenuItem(
                            text = { Text(stringResource(R.string.ai_deny_with_reason)) },
                            onClick = { more = false; mode = DecisionMode.REASON },
                            modifier = Modifier.testTag("deny-with-reason"),
                        )
                    }
                }
            }
            if (style == null) Spacer(Modifier.weight(1f))
            if (onApprove != null && onDeny != null) {
                val answers = @Composable {
                    OutlinedButton(onClick = onDeny, shapes = ButtonDefaults.shapes(), modifier = Modifier.testTag("deny")) {
                        Text(stringResource(R.string.ai_deny), maxLines = 1)
                    }
                    Button(onClick = onApprove, shapes = ButtonDefaults.shapes(), modifier = Modifier.testTag("approve")) {
                        Text(stringResource(R.string.ai_approve), maxLines = 1)
                    }
                }
                if (style != null) ApprovalActions(true, Modifier.weight(1f), answers) else answers()
            }
        }
    }
}

/** On a narrow card, each action can move to its own line without reducing the hit target. */
@Composable
private fun ApprovalActions(wrap: Boolean, modifier: Modifier = Modifier, content: @Composable () -> Unit) {
    val spacing = Arrangement.spacedBy(AiSpacing.s, Alignment.End)
    if (wrap) {
        FlowRow(modifier.fillMaxWidth(), horizontalArrangement = spacing, verticalArrangement = Arrangement.spacedBy(AiSpacing.xs)) {
            content()
        }
    } else {
        Row(modifier.fillMaxWidth(), horizontalArrangement = spacing) { content() }
    }
}

private enum class DecisionMode { NONE, REASON, EDIT }

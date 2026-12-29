package dev.ai.elements.ui.chat

import dev.ai.elements.ui.icons.AiIcons
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Surface
import androidx.compose.material3.contentColorFor
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.LocalAiElementStyle
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import dev.ai.elements.ui.R
import dev.ai.elements.ui.theme.AiSize
import dev.ai.elements.ui.theme.AiSpacing

/** A choice in a [Question]; [id] is what [QuestionAnswer.selected] reports. */
@Immutable
data class QuestionOption(val id: String, val label: String, val description: String? = null)

/** What the user answered: chosen option ids and/or their own text. */
@Immutable
data class QuestionAnswer(val selected: List<String>, val text: String? = null)

/**
 * The agent asks the user something (AI Elements `<Question>`): one or
 * several of [options], and/or a free-text answer when [allowOther]. Once
 * [answered], the card shows the answer read-only.
 */
@Composable
fun Question(
    prompt: String,
    options: List<QuestionOption>,
    onSubmit: (QuestionAnswer) -> Unit,
    modifier: Modifier = Modifier,
    description: String? = null,
    multiple: Boolean = false,
    allowOther: Boolean = true,
    answered: QuestionAnswer? = null,
) {
    var selected by rememberSaveable(prompt) { mutableStateOf(answered?.selected.orEmpty()) }
    var other by rememberSaveable(prompt) { mutableStateOf(answered?.text.orEmpty()) }
    var submitted by rememberSaveable(prompt) { mutableStateOf(false) }
    val locked = answered != null || submitted
    val canSubmit = !locked && (selected.isNotEmpty() || other.isNotBlank())
    fun submit() {
        if (!canSubmit || submitted) return
        submitted = true
        onSubmit(QuestionAnswer(selected, other.trim().ifEmpty { null }))
    }

    val style = LocalAiElementStyle.current[AiElementSlot.Form]
    val container = style?.containerColor ?: MaterialTheme.colorScheme.surfaceContainerLow
    Surface(
        color = container, contentColor = style?.contentColor ?: contentColorFor(container),
        shape = style?.shape ?: MaterialTheme.shapes.medium,
        border = style?.border, shadowElevation = style?.shadowElevation ?: 0.dp,
        modifier = modifier.fillMaxWidth().testTag("question"),
    ) {
        Column(Modifier.padding(vertical = AiSpacing.l), verticalArrangement = Arrangement.spacedBy(AiSpacing.xs)) {
            Row(horizontalArrangement = Arrangement.spacedBy(AiSpacing.s), modifier = Modifier.padding(horizontal = AiSpacing.l)) {
                Icon(AiIcons.HelpOutline, null, Modifier.size(20.dp), tint = MaterialTheme.colorScheme.primary)
                Column(Modifier.weight(1f)) {
                    Text(prompt, style = MaterialTheme.typography.titleSmall)
                    description?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                }
            }
            Column(Modifier.padding(top = AiSpacing.xs).then(if (multiple) Modifier else Modifier.selectableGroup())) {
                options.forEach { option ->
                    val checked = option.id in (answered?.selected ?: selected)
                    val toggle = {
                        if (!multiple) other = ""
                        selected = if (multiple) (if (checked) selected - option.id else selected + option.id) else listOf(option.id)
                    }
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier
                            .fillMaxWidth()
                            .then(
                                if (multiple) Modifier.toggleable(checked, enabled = !locked, role = Role.Checkbox) { toggle() }
                                else Modifier.selectable(checked, enabled = !locked, role = Role.RadioButton) { toggle() },
                            )
                            .heightIn(min = AiSize.touchTarget)
                            .padding(horizontal = AiSpacing.s)
                            .testTag("question-option-${option.id}"),
                    ) {
                        if (multiple) Checkbox(checked, onCheckedChange = null, enabled = !locked, modifier = Modifier.padding(AiSpacing.s))
                        else RadioButton(checked, onClick = null, enabled = !locked, modifier = Modifier.padding(AiSpacing.s))
                        Column(Modifier.weight(1f).padding(vertical = AiSpacing.s)) {
                            Text(option.label, style = MaterialTheme.typography.bodyLarge)
                            option.description?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                        }
                    }
                }
            }
            if (allowOther) {
                OutlinedTextField(
                    value = answered?.text ?: if (answered == null) other else "",
                    onValueChange = { other = it; if (!multiple && it.isNotBlank()) selected = emptyList() },
                    enabled = !locked,
                    placeholder = { Text(stringResource(R.string.ai_other_answer)) },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                    keyboardActions = KeyboardActions(onSend = { submit() }),
                    modifier = Modifier.fillMaxWidth().padding(horizontal = AiSpacing.l).testTag("question-other"),
                )
            }
            if (!locked) {
                Button(onClick = ::submit, enabled = canSubmit, modifier = Modifier.align(Alignment.End).padding(start = AiSpacing.l, end = AiSpacing.l, top = AiSpacing.xs).testTag("question-submit")) {
                    Text(stringResource(R.string.ai_submit))
                }
            }
        }
    }
}

package dev.ai.elements.ui.chat

import androidx.compose.ui.semantics.Role
import androidx.compose.ui.draw.clip
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Checkbox
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.selectable
import dev.ai.elements.ui.icons.AiIcons
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import dev.ai.elements.ui.theme.AiElementSlot
import dev.ai.elements.ui.theme.LocalAiElementStyle
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.Composable
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import dev.ai.elements.core.chat.InputRequest
import dev.ai.elements.core.chat.InputResponse
import dev.ai.elements.ui.R
import dev.ai.elements.ui.theme.AiSpacing
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.put

/**
 * The agent (or a tool's server) asks the user for something: a form built from the request's
 * JSON Schema, a link to complete out of band, or a plain confirmation. Protocol-neutral — the
 * same card answers an AG-UI interrupt and an MCP elicitation.
 *
 * Test tags: `input-request`, `input-field-<property>`, `input-submit`, `input-decline`,
 * `input-open-url`.
 */
@Composable
fun InputRequestCard(request: InputRequest, onRespond: (InputResponse) -> Unit, modifier: Modifier = Modifier) {
    var responded by rememberSaveable(request.id) { mutableStateOf(false) }
    val draft = remember(request) { InputDraft(request) }
    InputCard(draft, responded, modifier) {
        if (!responded) {
            responded = true
            onRespond(it)
        }
    }
}

/**
 * In-memory form state for one pending [request]. Keep it above a tab or task switcher.
 * Allocate a fresh draft per owner, turn and request revision, even when schemas match.
 * Drop it when access ends. It is neither a persisted response nor an approval.
 */
class InputDraft(val request: InputRequest) {
    internal val form = request.schema?.let { FormValues(it) }
    internal var sent by mutableStateOf(false)

    /** Re-enable editing only after the host knows the previous submission was not accepted. */
    fun allowRetry() { sent = false }
}

/** Render the same [draft] again after navigating away, without resubmitting its contents. */
@Composable
fun InputDraftCard(draft: InputDraft, onRespond: (InputResponse) -> Unit, modifier: Modifier = Modifier) {
    InputCard(draft, draft.sent, modifier) {
        if (!draft.sent) {
            draft.sent = true
            onRespond(it)
        }
    }
}

@Composable
private fun InputCard(draft: InputDraft, responded: Boolean, modifier: Modifier, respond: (InputResponse) -> Unit) {
    val request = draft.request
    val style = LocalAiElementStyle.current[AiElementSlot.Form]
    val container = style?.containerColor ?: MaterialTheme.colorScheme.secondaryContainer
    Surface(
        color = container, contentColor = style?.contentColor ?: MaterialTheme.colorScheme.onSecondaryContainer,
        shape = style?.shape ?: MaterialTheme.shapes.medium,
        border = style?.border, shadowElevation = style?.shadowElevation ?: 0.dp,
        modifier = modifier.fillMaxWidth().testTag("input-request"),
    ) {
        Column(Modifier.padding(AiSpacing.l), verticalArrangement = Arrangement.spacedBy(AiSpacing.m)) {
            Row(horizontalArrangement = Arrangement.spacedBy(AiSpacing.s), verticalAlignment = Alignment.Top) {
                Icon(AiIcons.HelpOutline, null, Modifier.size(20.dp))
                Column(Modifier.weight(1f)) {
                    Text(request.message, style = MaterialTheme.typography.titleSmall)
                    request.source?.let { Text(stringResource(R.string.ai_input_from, it), style = MaterialTheme.typography.bodySmall) }
                }
            }
            if (responded) return@Column
            val url = request.url
            val form = draft.form
            when {
                url != null -> {
                    val uriHandler = LocalUriHandler.current
                    Text(url, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.primary)
                    Actions(
                        onDecline = { respond(InputResponse.Decline) },
                        primary = stringResource(R.string.ai_input_done),
                        onPrimary = { respond(InputResponse.Accept()) },
                    ) {
                        OutlinedButton(onClick = { uriHandler.openUri(url) }, modifier = Modifier.testTag("input-open-url")) {
                            Icon(AiIcons.OpenInNew, null, Modifier.size(18.dp))
                            Text(stringResource(R.string.ai_input_open_link), Modifier.padding(start = 6.dp))
                        }
                    }
                }
                form != null -> FormContent(form, onSubmit = { respond(InputResponse.Accept(it)) }, onDecline = { respond(InputResponse.Decline) })
                else -> Actions(onDecline = { respond(InputResponse.Decline) }, primary = stringResource(R.string.ai_submit), onPrimary = { respond(InputResponse.Accept()) })
            }
        }
    }
}

@Composable
private fun Actions(onDecline: () -> Unit, primary: String, onPrimary: () -> Unit, enabled: Boolean = true, extra: @Composable () -> Unit = {}) {
    FlowRow(
        horizontalArrangement = Arrangement.spacedBy(AiSpacing.s, Alignment.End),
        verticalArrangement = Arrangement.spacedBy(AiSpacing.xs),
        modifier = Modifier.fillMaxWidth(),
    ) {
        extra()
        OutlinedButton(onClick = onDecline, modifier = Modifier.testTag("input-decline")) { Text(stringResource(R.string.ai_input_decline)) }
        Button(onClick = onPrimary, enabled = enabled, modifier = Modifier.testTag("input-submit")) { Text(primary) }
    }
}

/**
 * A form for a flat JSON Schema object (MCP elicitation's restricted schema, AG-UI
 * `responseSchema`): text (with `format` email / uri / date), numbers with `minimum` / `maximum`,
 * booleans, single choices (`enum`, `oneOf` / `anyOf` of `{const, title, description}`) and multiple
 * choices (arrays of those, `minItems` / `maxItems`). A choice whose `anyOf` also allows a plain
 * `{"type": "string"}` offers the user's own answer ("Other"), as Pydantic AI Harness `AskUser`
 * questions do. Choices with descriptions or an own answer show as a list, others as chips.
 * Defaults pre-fill; `required` fields must be set before submitting.
 */
@Composable
fun SchemaForm(schema: JsonObject, onSubmit: (JsonObject) -> Unit, onDecline: () -> Unit, modifier: Modifier = Modifier) {
    FormContent(remember(schema) { FormValues(schema) }, onSubmit, onDecline, modifier)
}

internal class FormValues(schema: JsonObject) {
    val fields = SchemaField.all(schema)
    val values = mutableStateMapOf<String, Any>().apply {
        fields.forEach { field -> field.initial()?.let { put(field.name, it) } }
    }
}

@Composable
private fun FormContent(form: FormValues, onSubmit: (JsonObject) -> Unit, onDecline: () -> Unit, modifier: Modifier = Modifier) {
    val fields = form.fields
    val values = form.values
    val errors = fields.associate { it.name to it.error(values[it.name]) }
    Column(modifier, verticalArrangement = Arrangement.spacedBy(AiSpacing.m)) {
        fields.forEach { field -> Field(field, values[field.name], errors[field.name]) { values[field.name] = it } }
        Actions(
            onDecline = onDecline,
            primary = stringResource(R.string.ai_submit),
            onPrimary = { onSubmit(buildJsonObject { fields.forEach { f -> f.toJson(values[f.name])?.let { put(f.name, it) } } }) },
            enabled = errors.values.all { it == null },
        )
    }
}

@Composable
private fun Field(field: SchemaField, value: Any?, error: FieldError?, onChange: (Any) -> Unit) {
    val label = field.title + if (field.required) " *" else ""
    val tag = Modifier.testTag("input-field-${field.name}")
    Column(verticalArrangement = Arrangement.spacedBy(AiSpacing.xs)) {
        when (field.kind) {
            SchemaField.Kind.BOOLEAN -> Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                Text(label, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
                Switch(checked = value == true, onCheckedChange = { onChange(it) }, modifier = tag)
            }
            SchemaField.Kind.CHOICE, SchemaField.Kind.CHOICES -> {
                Text(label, style = MaterialTheme.typography.bodyMedium)
                // A question reads before its options.
                field.description?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                val picked = value as? SchemaField.Picked ?: SchemaField.Picked()
                val single = field.kind == SchemaField.Kind.CHOICE
                fun toggle(id: String) = onChange(
                    SchemaField.Picked(if (single) setOf(id) else if (id in picked.selected) picked.selected - id else picked.selected + id),
                )
                if (field.asList) {
                    // Like AI Elements <Question>: options with what they mean, and the user's own answer.
                    Column(tag.selectableGroup()) {
                        field.options.forEach { option ->
                            ChoiceRow(option, selected = option.value in picked.selected, single = single, fieldName = field.name) { toggle(option.value) }
                        }
                        if (field.allowsOther) {
                            OutlinedTextField(
                                value = picked.other,
                                onValueChange = { onChange(SchemaField.Picked(other = it)) },
                                placeholder = { Text(stringResource(R.string.ai_input_other)) },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth().padding(top = AiSpacing.xs).testTag("input-other-${field.name}"),
                            )
                        }
                    }
                } else {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(AiSpacing.s), modifier = tag) {
                        field.options.forEach { option ->
                            FilterChip(
                                selected = option.value in picked.selected,
                                onClick = { toggle(option.value) },
                                label = { Text(option.title) },
                                modifier = Modifier.testTag("input-option-${field.name}-${option.value}"),
                            )
                        }
                    }
                }
            }
            SchemaField.Kind.TEXT, SchemaField.Kind.NUMBER -> OutlinedTextField(
                value = value as? String ?: "",
                onValueChange = { onChange(it) },
                label = { Text(label) },
                singleLine = true,
                isError = error != null && error != FieldError.Missing,
                keyboardOptions = KeyboardOptions(keyboardType = field.keyboard),
                modifier = tag.fillMaxWidth(),
            )
        }
        val hint = when (error) {
            null, FieldError.Missing -> field.description.takeIf { field.kind != SchemaField.Kind.CHOICE && field.kind != SchemaField.Kind.CHOICES }
            FieldError.NotANumber -> stringResource(R.string.ai_input_invalid_number)
            FieldError.NotAnEmail -> stringResource(R.string.ai_input_invalid_email)
            is FieldError.Below -> stringResource(R.string.ai_input_min, error.limit)
            is FieldError.Above -> stringResource(R.string.ai_input_max, error.limit)
        }
        hint?.let {
            Text(it, style = MaterialTheme.typography.bodySmall, color = if (error != null && error != FieldError.Missing) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable
private fun ChoiceRow(option: SchemaField.Option, selected: Boolean, single: Boolean, fieldName: String, onClick: () -> Unit) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier = Modifier
            .fillMaxWidth()
            .clip(MaterialTheme.shapes.small)
            .then(
                if (single) Modifier.selectable(selected, role = Role.RadioButton, onClick = onClick)
                else Modifier.toggleable(selected, role = Role.Checkbox, onValueChange = { onClick() }),
            )
            .heightIn(min = 48.dp)
            .testTag("input-option-$fieldName-${option.value}"),
    ) {
        if (single) RadioButton(selected = selected, onClick = null) else Checkbox(checked = selected, onCheckedChange = null)
        Column(Modifier.padding(start = AiSpacing.s, top = AiSpacing.xs, bottom = AiSpacing.xs)) {
            Text(option.title, style = MaterialTheme.typography.bodyMedium)
            option.description?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        }
    }
}

internal sealed interface FieldError {
    data object Missing : FieldError
    data object NotANumber : FieldError
    data object NotAnEmail : FieldError
    data class Below(val limit: String) : FieldError
    data class Above(val limit: String) : FieldError
}

/** One property of a flat object schema, as the form renders and validates it. */
internal data class SchemaField(
    val name: String,
    val title: String,
    val description: String?,
    val kind: Kind,
    val required: Boolean,
    val integer: Boolean = false,
    val format: String? = null,
    val options: List<Option> = emptyList(),
    /** The choice also accepts the user's own text (a plain string alternative). */
    val allowsOther: Boolean = false,
    val minItems: Int? = null,
    val maxItems: Int? = null,
    val minimum: Double? = null,
    val maximum: Double? = null,
    val minLength: Int? = null,
    val maxLength: Int? = null,
    val default: JsonElement? = null,
) {
    enum class Kind { TEXT, NUMBER, BOOLEAN, CHOICE, CHOICES }

    data class Option(val value: String, val title: String, val description: String? = null)

    /** A choice's value: the picked options, or the user's own answer (which replaces them). */
    data class Picked(val selected: Set<String> = emptySet(), val other: String = "")

    /** Options with descriptions, or an own answer, read better as a list than as chips. */
    val asList: Boolean get() = allowsOther || options.any { it.description != null }

    val keyboard: KeyboardType
        get() = when {
            kind == Kind.NUMBER -> if (integer) KeyboardType.Number else KeyboardType.Decimal
            format == "email" -> KeyboardType.Email
            format == "uri" -> KeyboardType.Uri
            else -> KeyboardType.Text
        }

    /** The pre-filled value: the schema's `default`. */
    fun initial(): Any? = when (kind) {
        Kind.BOOLEAN -> (default as? JsonPrimitive)?.booleanOrNull ?: false
        Kind.CHOICE -> (default as? JsonPrimitive)?.contentOrNull?.let { Picked(setOf(it)) }
        Kind.CHOICES -> (default as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull }?.toSet()?.let { Picked(it) }
        Kind.TEXT, Kind.NUMBER -> (default as? JsonPrimitive)?.contentOrNull
    }

    fun error(value: Any?): FieldError? {
        val text = (value as? String)?.trim()
        val empty = when (kind) {
            Kind.BOOLEAN -> false
            Kind.CHOICE, Kind.CHOICES -> (value as? Picked).let { it == null || (it.selected.isEmpty() && it.other.isBlank()) }
            Kind.TEXT, Kind.NUMBER -> text.isNullOrEmpty()
        }
        if (empty) return if (required) FieldError.Missing else null
        return when (kind) {
            Kind.NUMBER -> {
                val n = text!!.toDoubleOrNull()?.takeIf { !integer || it % 1.0 == 0.0 } ?: return FieldError.NotANumber
                when {
                    minimum != null && n < minimum -> FieldError.Below(minimum.show())
                    maximum != null && n > maximum -> FieldError.Above(maximum.show())
                    else -> null
                }
            }
            Kind.TEXT -> when {
                format == "email" && !text!!.matches(Regex("[^@\\s]+@[^@\\s]+\\.[^@\\s]+")) -> FieldError.NotAnEmail
                minLength != null && text!!.length < minLength -> FieldError.Below(minLength.toString())
                maxLength != null && text!!.length > maxLength -> FieldError.Above(maxLength.toString())
                else -> null
            }
            Kind.CHOICES -> {
                val count = (value as Picked).let { if (it.other.isNotBlank()) 1 else it.selected.size }
                when {
                    minItems != null && count < minItems -> FieldError.Below(minItems.toString())
                    maxItems != null && count > maxItems -> FieldError.Above(maxItems.toString())
                    else -> null
                }
            }
            else -> null
        }
    }

    /** The value as JSON for the answer; null leaves an unset optional field out. */
    fun toJson(value: Any?): JsonElement? = when (kind) {
        Kind.BOOLEAN -> JsonPrimitive(value == true)
        Kind.CHOICE -> (value as? Picked)?.let { p -> p.other.trim().ifEmpty { null } ?: p.selected.firstOrNull() }?.let(::JsonPrimitive)
        Kind.CHOICES -> (value as? Picked)?.let { p ->
            p.other.trim().takeIf { it.isNotEmpty() }?.let { JsonArray(listOf(JsonPrimitive(it))) }
                ?: p.selected.takeIf { it.isNotEmpty() }?.let { set -> JsonArray(options.map { it.value }.filter { it in set }.map(::JsonPrimitive)) }
        }
        Kind.NUMBER -> (value as? String)?.trim()?.toDoubleOrNull()?.let { if (integer) JsonPrimitive(it.toLong()) else JsonPrimitive(it) }
        Kind.TEXT -> (value as? String)?.takeIf { it.isNotBlank() }?.let(::JsonPrimitive)
    }

    companion object {
        private fun Double.show() = if (this % 1.0 == 0.0) toLong().toString() else toString()

        /** The fields of [schema]'s `properties`, in order. */
        fun all(schema: JsonObject): List<SchemaField> {
            val required = (schema["required"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull }.orEmpty().toSet()
            val properties = schema["properties"] as? JsonObject ?: return emptyList()
            return properties.mapNotNull { (name, value) -> (value as? JsonObject)?.let { of(name, it, name in required) } }
        }

        private fun JsonObject.str(key: String) = (this[key] as? JsonPrimitive)?.contentOrNull
        private fun JsonObject.num(key: String) = (this[key] as? JsonPrimitive)?.doubleOrNull

        /** `enum` (+ `enumNames`) or `oneOf` / `anyOf` of `{const, title, description}`. */
        private fun options(p: JsonObject): List<Option> {
            (p["enum"] as? JsonArray)?.let { values ->
                val names = (p["enumNames"] as? JsonArray)?.map { (it as? JsonPrimitive)?.contentOrNull }
                return values.mapIndexedNotNull { i, v -> (v as? JsonPrimitive)?.contentOrNull?.let { Option(it, names?.getOrNull(i) ?: it) } }
            }
            return alternatives(p).mapNotNull { o -> o.str("const")?.let { c -> Option(c, o.str("title") ?: c, o.str("description")) } }
        }

        private fun alternatives(p: JsonObject) = ((p["oneOf"] ?: p["anyOf"]) as? JsonArray).orEmpty().mapNotNull { it as? JsonObject }

        /** An `anyOf` alternative that is any string (no `const` / `enum`): the user's own answer. */
        private fun allowsOther(p: JsonObject) = (p["anyOf"] as? JsonArray) != null &&
            alternatives(p).any { it.str("type") == "string" && "const" !in it && "enum" !in it }

        fun of(name: String, p: JsonObject, required: Boolean): SchemaField {
            val type = p.str("type")
            val base = SchemaField(
                name = name,
                title = p.str("title") ?: name,
                description = p.str("description"),
                kind = Kind.TEXT,
                required = required,
                default = p["default"],
            )
            val single = options(p)
            val items = p["items"] as? JsonObject
            return when {
                type == "boolean" -> base.copy(kind = Kind.BOOLEAN)
                type == "array" && items != null -> base.copy(
                    kind = Kind.CHOICES, options = options(items), allowsOther = allowsOther(items),
                    minItems = p.num("minItems")?.toInt(), maxItems = p.num("maxItems")?.toInt(),
                )
                single.isNotEmpty() -> base.copy(kind = Kind.CHOICE, options = single, allowsOther = allowsOther(p))
                type == "integer" || type == "number" -> base.copy(kind = Kind.NUMBER, integer = type == "integer", minimum = p.num("minimum"), maximum = p.num("maximum"))
                else -> base.copy(format = p.str("format"), minLength = p.num("minLength")?.toInt(), maxLength = p.num("maxLength")?.toInt())
            }
        }
    }
}

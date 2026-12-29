package dev.ai.elements.core.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject

/** Who produced a [Message]. Mirrors the AI SDK `UIMessage.role`. */
@Serializable
enum class Role { USER, ASSISTANT }

/** Chat lifecycle, mirroring the AI SDK `useChat().status`. */
enum class ChatStatus {
    /** Idle; a new message can be sent. */
    READY,

    /** Request sent, nothing received yet. */
    SUBMITTED,

    /** Parts are streaming in. */
    STREAMING,

    /** The last request failed; see [dev.ai.elements.core.chat.ChatState.error]. */
    ERROR,
}

/**
 * A chat message: an ordered list of [Part]s, the same shape as the AI SDK
 * `UIMessage`. Assistant messages usually interleave reasoning, tool calls and
 * text across several agent steps.
 */
@Serializable
data class Message(
    val id: String,
    val role: Role,
    val parts: List<Part> = emptyList(),
    val createdAt: Long = 0L,
    val usage: Usage? = null,
    /**
     * Other versions of this reply (AI Elements `<Branch>`): regenerating keeps
     * the previous answer here instead of discarding it. Oldest first.
     */
    val alternatives: List<Message> = emptyList(),
    /**
     * App- or protocol-defined metadata (AI SDK `UIMessage.metadata`), e.g. the
     * A2A `contextId` / `taskId` a remote agent's reply belongs to.
     */
    val metadata: JsonObject? = null,
) {
    /** All versions in creation order, this one included. */
    val versions: List<Message>
        get() = (alternatives + copy(alternatives = emptyList())).sortedBy { it.createdAt }

    /** 0-based position of this version within [versions]. */
    val versionIndex: Int
        get() = versions.indexOfFirst { it.id == id }

    /** Concatenated text of all [TextPart]s. */
    val text: String
        get() = parts.filterIsInstance<TextPart>().joinToString("\n\n") { it.text }

    val isStreaming: Boolean
        get() = parts.any { it.isStreaming }
}

/** One piece of a [Message]: text, reasoning, a tool call, a file, a source or custom data. */
@Serializable
sealed interface Part {
    val id: String
    val isStreaming: Boolean get() = false
}

/** Answer text (Markdown); [isStreaming] while tokens are still arriving. */
@Serializable
@SerialName("text")
data class TextPart(
    override val id: String,
    val text: String,
    override val isStreaming: Boolean = false,
) : Part

/** The model's reasoning; [durationMs] is how long it thought, once finished. */
@Serializable
@SerialName("reasoning")
data class ReasoningPart(
    override val id: String,
    val text: String,
    override val isStreaming: Boolean = false,
    val startedAt: Long = 0L,
    val durationMs: Long? = null,
) : Part

/** Token usage of one assistant turn (summed across agent steps). */
@Serializable
data class Usage(val inputTokens: Int = 0, val outputTokens: Int = 0) {
    val totalTokens: Int get() = inputTokens + outputTokens
    operator fun plus(other: Usage) = Usage(inputTokens + other.inputTokens, outputTokens + other.outputTokens)
}

/** Life cycle of a tool call: input streaming → available → (approval) → output / error / denied. */
@Serializable
enum class ToolState {
    INPUT_STREAMING,
    INPUT_AVAILABLE,

    /** Waiting for the user to approve or deny (AI Elements `<Confirmation>`). */
    APPROVAL_REQUESTED,
    OUTPUT_AVAILABLE,
    OUTPUT_ERROR,
    OUTPUT_DENIED,
}

/**
 * One tool invocation. [id] is the tool call id; [input] is the raw JSON
 * arguments and [output] the tool result as text.
 *
 * @property title human-readable label (AI SDK `title`), e.g. an MCP tool's
 *   title and server; UIs fall back to [name].
 * @property preliminary [output] is an interim result that later updates will
 *   replace (AI SDK preliminary tool results).
 * @property subagent the live run of a delegated agent (AI SDK subagent
 *   pattern): the nested reply with its own reasoning, tool calls and text.
 */
@Serializable
@SerialName("tool")
data class ToolPart(
    override val id: String,
    val name: String,
    val state: ToolState = ToolState.INPUT_STREAMING,
    val input: String = "",
    val output: String? = null,
    val errorText: String? = null,
    val title: String? = null,
    val preliminary: Boolean = false,
    val subagent: Message? = null,
    /** What the call is, for rendering; set by the protocol mapping or the tool, never guessed by the UI. */
    val kind: ToolKind = ToolKind.Function,
    /** Who provides the tool when it is not the agent itself, e.g. an MCP server's name. */
    val source: String? = null,
    /** What the call does to the world (ACP `ToolKind`); decides how a step is shown. Set upstream, like [kind]. */
    val category: ToolCategory? = null,
    /** The file path or URL the call acts on (ACP `ToolCallLocation`), when it has one. */
    val location: String? = null,
    /** While [ToolState.APPROVAL_REQUESTED]: what the approval can answer besides yes / no. */
    val approvalAnswers: ApprovalAnswers = ApprovalAnswers.All,
) : Part {
    override val isStreaming: Boolean
        get() = state == ToolState.INPUT_STREAMING || state == ToolState.INPUT_AVAILABLE ||
            state == ToolState.APPROVAL_REQUESTED

    /** [title] or, failing that, the tool [name]. */
    val displayName: String get() = title ?: name
}

/**
 * What a backend's approval can carry back besides approve / deny: a [reason] (AI SDK
 * `approval.reason`, AG-UI resume `reason`) and [editInput], arguments the user changed
 * (AG-UI `editedArgs`, the on-device loop). The UI offers only these.
 */
@Serializable
data class ApprovalAnswers(val reason: Boolean = true, val editInput: Boolean = true) {
    companion object {
        val All = ApprovalAnswers()
        val YesNo = ApprovalAnswers(reason = false, editInput = false)
    }
}

/**
 * The protocol-independent meaning of a tool call. Backends map their protocol onto it (an
 * on-device tool declares it, AG-UI `SUBAGENT_*` runs and the Pydantic AI Harness tool
 * conventions are translated in `core`), so UI elements only ever look at this.
 */
@Serializable
sealed interface ToolKind {
    /** An ordinary function call. */
    @Serializable
    @SerialName("function")
    data object Function : ToolKind

    /** Hands [task] to another agent ([agent]); its run arrives as [ToolPart.subagent]. */
    @Serializable
    @SerialName("delegation")
    data class Delegation(val agent: String? = null, val task: String? = null) : ToolKind

    /** Loads a skill's instructions ([skill] is its name). */
    @Serializable
    @SerialName("skill")
    data class Skill(val skill: String? = null) : ToolKind
}

/**
 * What a tool call does, in the vocabulary of the Agent Client Protocol's `ToolKind` (read, edit,
 * delete, move, search, execute, think, fetch, switch_mode, other), which Pydantic AI Harness also uses for its
 * file-system and shell tools. Elements pick a step's view from it: a terminal for [EXECUTE], a
 * diff for [EDIT], a browser frame for [FETCH].
 */
@Serializable
enum class ToolCategory {
    @SerialName("read") READ,
    @SerialName("edit") EDIT,
    @SerialName("delete") DELETE,
    @SerialName("move") MOVE,
    @SerialName("search") SEARCH,
    @SerialName("execute") EXECUTE,
    @SerialName("think") THINK,
    @SerialName("fetch") FETCH,
    @SerialName("switch_mode") SWITCH_MODE,
    @SerialName("other") OTHER,
}

/** A candidate link (see Message.sourceDetails for citation evidence), shown by the UI Sources element and inline citations. */
@Serializable
@SerialName("source")
data class SourcePart(
    override val id: String,
    val url: String,
    val title: String = url,
) : Part

/**
 * A file: a user attachment or a model-generated file. [url] is an `https:` URL
 * or a `data:` URL (base64), as in the AI SDK `FileUIPart`.
 */
@Serializable
@SerialName("file")
data class FilePart(
    override val id: String,
    val mediaType: String,
    val url: String,
    val filename: String? = null,
) : Part {
    val isImage: Boolean get() = mediaType.startsWith("image/")

    /** Base64 payload of a `data:` URL, or null for remote URLs. */
    val base64Data: String? get() = if (url.startsWith("data:")) url.substringAfter("base64,", "").ifEmpty { null } else null
}

/**
 * Structured, app-defined data streamed by the agent — the AI SDK `data-*`
 * parts (e.g. `data-plan`, `data-task`). A later part with the same [id]
 * replaces the earlier one, so agents can update it live.
 *
 * @property name the type without the `data-` prefix.
 */
@Serializable
@SerialName("data")
data class DataPart(
    override val id: String,
    val name: String,
    val data: JsonElement,
) : Part {
    companion object {
        /**
         * The name of the agent's shared state (a JSON object the agent keeps in sync with the UI,
         * e.g. AG-UI `STATE_SNAPSHOT` / `STATE_DELTA`). Its `plan` / `task` keys use the data shapes above.
         */
        const val STATE = "state"

        /**
         * A2UI (open generative-UI protocol) messages as a JSON array: agent-to-renderer messages on
         * assistant turns, renderer-to-agent messages (a user `action`) on user turns. Transports map
         * their A2UI binding onto it (AG-UI `a2ui-surface` activities, A2A `application/a2ui+json` parts).
         */
        const val A2UI = "a2ui"

        /** The renderer's data models (A2UI `renderer_data_model.json`) sent along with an [A2UI] action. */
        const val A2UI_DATA_MODEL = "a2ui-data-model"

        /** The A2UI media type in transports. */
        const val A2UI_MEDIA_TYPE = "application/a2ui+json"

        /**
         * An MCP App (MCP Apps extension `io.modelcontextprotocol/ui`) for a tool call, as a JSON
         * object: `server` (id), `serverName`, `resourceUri` (`ui://…`), `tool` (the MCP tool),
         * `toolCallId`, `input` and, once the call returns, `result` (the MCP `CallToolResult`).
         * In-process only: the MCP client that ran the tool adds it.
         */
        const val MCP_APP = "mcp-app"

        /**
         * Context for the model on a user turn, as `{"description": …, "value": …}` (e.g. what an
         * MCP App shows, from `ui/update-model-context`). Not shown as the user's words: on-device
         * models get it as text before the turn, AG-UI as `RunAgentInput.context`, the AI SDK as a
         * `data-model-context` part.
         */
        const val MODEL_CONTEXT = "model-context"
    }
}

/** A prompt suggestion chip. */
data class Suggestion(val text: String, val label: String = text)

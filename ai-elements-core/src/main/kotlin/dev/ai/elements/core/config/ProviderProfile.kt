package dev.ai.elements.core.config

import dev.ai.elements.core.agent.AgentTool
import dev.ai.elements.core.agent.BuiltinTools
import dev.ai.elements.core.auth.OAuthBackend
import dev.ai.elements.core.auth.OAuthProvider
import dev.ai.elements.core.auth.TokenSource
import dev.ai.elements.core.chat.ChatBackend
import dev.ai.elements.core.chat.ToolApprover
import dev.ai.elements.core.http.DefaultHttpClient
import dev.ai.elements.core.http.getJson
import dev.ai.elements.core.protocol.agui.AgUiBackend
import dev.ai.elements.core.protocol.agui.AgUiEventLog
import dev.ai.elements.core.protocol.aisdk.UiMessageStreamBackend
import dev.ai.elements.core.provider.anthropic.AnthropicBackend
import dev.ai.elements.core.provider.gemini.GeminiBackend
import dev.ai.elements.core.provider.mock.MockAgentBackend
import dev.ai.elements.core.provider.ollama.OllamaBackend
import dev.ai.elements.core.provider.openai.OpenAiChatBackend
import dev.ai.elements.core.provider.openai.OpenAiResponsesBackend
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient

/** The wire protocol a provider speaks; decides which [ChatBackend] is built. */
@Serializable
enum class ProviderKind(val label: String, val needsKey: Boolean, val serverSideAgent: Boolean = false) {
    MOCK("Offline demo", needsKey = false),
    AGENT_SERVER("AI SDK stream (v5 UI / v4 Data)", needsKey = false, serverSideAgent = true),
    AG_UI("AG-UI", needsKey = false, serverSideAgent = true),
    OPENAI("OpenAI Chat Completions", needsKey = true),
    OPENAI_RESPONSES("OpenAI Responses", needsKey = true),
    ANTHROPIC("Anthropic Messages", needsKey = true),
    GEMINI("Gemini", needsKey = true),
    OLLAMA("Ollama native", needsKey = false),

    /** A remote A2A agent; built by `ai-elements-a2a` (`A2aBackend`), not by [ProviderProfile.createBackend]. */
    A2A("A2A agent", needsKey = false, serverSideAgent = true),

    /**
     * An Agent Client Protocol agent (a coding agent) at a `ws://` / `wss://` URL; built by
     * `ai-elements-acp` (`AcpBackend`), not by [ProviderProfile.createBackend].
     */
    ACP("ACP agent", needsKey = false, serverSideAgent = true),
}

/**
 * One configured agent provider. The API key is not part of the profile — it
 * lives encrypted in [SecretStore], keyed by [id].
 *
 * @property useTools expose on-device tools to client-side agent loops (servers
 *   that run the agent themselves bring their own tools).
 */
@Serializable
data class ProviderProfile(
    val id: String,
    val name: String,
    val kind: ProviderKind,
    val baseUrl: String = "",
    val model: String = "",
    val useTools: Boolean = true,
    val systemPrompt: String = DEFAULT_SYSTEM_PROMPT,
    val builtIn: Boolean = false,
    /** Signed in with OAuth instead of an API key (see [OAuthProvider]). */
    val oauth: OAuthProvider? = null,
) {
    /** Signed in with tokens (OpenRouter's sign-in yields a plain API key instead). */
    val usesTokens: Boolean get() = oauth != null && oauth != OAuthProvider.OPENROUTER

    /**
     * The backend for a signed-in profile: every turn takes a fresh access
     * token from [tokens] (refreshing as needed) and adds the provider's
     * account headers.
     */
    fun createOAuthBackend(
        tokens: TokenSource,
        tools: List<AgentTool> = BuiltinTools,
        approver: ToolApprover = ToolApprover.AlwaysApprove,
        instructions: String = "",
    ): ChatBackend {
        val provider = requireNotNull(oauth) { "$id is not an OAuth profile" }
        return OAuthBackend(tokens) { t -> createBackend(t.accessToken, tools, approver, provider.apiHeaders(t), instructions) }
    }

    /**
     * The backend for this profile.
     *
     * @param tools on-device tools: run by on-device loops, advertised to AG-UI servers as
     *   frontend tools, and executed for AI SDK servers that hand a call to the client.
     * @param instructions extra guidance (e.g. [dev.ai.elements.core.agent.Capability]
     *   instructions): appended to the system prompt of on-device loops and sent to AG-UI
     *   servers as `context`.
     * @param agUiEventLog where an AG-UI backend keeps its event log, for replays ([AgUiEventLog]).
     */
    fun createBackend(
        apiKey: String,
        tools: List<AgentTool> = BuiltinTools,
        approver: ToolApprover = ToolApprover.AlwaysApprove,
        headers: Map<String, String> = emptyMap(),
        instructions: String = "",
        agUiEventLog: AgUiEventLog? = null,
    ): ChatBackend {
        val agentTools = if (useTools) tools else emptyList()
        val base = baseUrl.trimEnd('/')
        return when (kind) {
            ProviderKind.MOCK -> MockAgentBackend(tools, approver)
            ProviderKind.AGENT_SERVER -> UiMessageStreamBackend("$base/api/chat", model, apiKey, agentTools, approver)
            ProviderKind.AG_UI -> AgUiBackend(
                "$base/api/agui", apiKey, agentTools, approver,
                context = listOfNotNull(instructions.takeIf { it.isNotBlank() }?.let { "Client capabilities" to it }),
                eventLog = agUiEventLog,
            )
            ProviderKind.OPENAI, ProviderKind.OPENAI_RESPONSES, ProviderKind.ANTHROPIC,
            ProviderKind.GEMINI, ProviderKind.OLLAMA ->
                createModelBackend(apiKey, DefaultHttpClient, tools, approver, headers, instructions)
            ProviderKind.A2A -> throw UnsupportedOperationException("A2A agents need the ai-elements-a2a module: A2aBackend(A2aAgent(\"$baseUrl\"))")
            ProviderKind.ACP -> throw UnsupportedOperationException("ACP agents need the ai-elements-acp module: AcpBackend(AcpAgent.webSocket(\"$baseUrl\"))")
        }
    }

    /**
     * Build a direct model client with a host-supplied HTTP transport. This keeps the same
     * protocol mapping, profile prompt and tool policy as [createBackend]. Remote agents
     * and scripted models do not use this path.
     */
    fun createModelBackend(
        apiKey: String,
        client: OkHttpClient,
        tools: List<AgentTool>,
        approver: ToolApprover,
        headers: Map<String, String> = emptyMap(),
        instructions: String = "",
    ): ChatBackend {
        val agentTools = if (useTools) tools else emptyList()
        val base = baseUrl.trimEnd('/')
        val system = listOf(systemPrompt, instructions).filter { it.isNotBlank() }.joinToString("\n\n")
        return when (kind) {
            ProviderKind.OPENAI -> OpenAiChatBackend(base, model, apiKey, system, agentTools, approver, client = client, extraHeaders = headers)
            ProviderKind.OPENAI_RESPONSES -> OpenAiResponsesBackend(base, model, apiKey, system, agentTools, approver, client = client, extraHeaders = headers)
            ProviderKind.ANTHROPIC -> AnthropicBackend(base, model, apiKey, system, agentTools, approver, client = client)
            ProviderKind.GEMINI -> GeminiBackend(base, model, apiKey, system, agentTools, approver, client = client)
            ProviderKind.OLLAMA -> OllamaBackend(base, model, system, agentTools, approver, client = client)
            else -> throw IllegalArgumentException("Expected a direct model profile.")
        }
    }

    /** Ask the provider which models it serves (for the model picker). */
    suspend fun listModels(apiKey: String, client: OkHttpClient = DefaultHttpClient): List<String> {
        fun ids(key: String, json: kotlinx.serialization.json.JsonObject) =
            json[key]?.jsonArray?.mapNotNull {
                it.jsonObject["id"]?.jsonPrimitive?.contentOrNull ?: it.jsonObject["name"]?.jsonPrimitive?.contentOrNull
            }.orEmpty()
        val base = baseUrl.trimEnd('/')
        return when (kind) {
            ProviderKind.MOCK -> listOf("mock-agent")
            ProviderKind.AGENT_SERVER, ProviderKind.AG_UI -> {
                val health = client.getJson("$base/health")
                listOfNotNull(health["default_model"]?.jsonPrimitive?.contentOrNull, "demo").distinct()
            }
            ProviderKind.OPENAI, ProviderKind.OPENAI_RESPONSES -> ids("data", client.getJson("$base/models", bearer(apiKey)))
            ProviderKind.OLLAMA -> ids("models", client.getJson("$base/api/tags"))
            ProviderKind.GEMINI -> ids("models", client.getJson("$base/v1beta/models", mapOf("x-goog-api-key" to apiKey)))
                .map { it.removePrefix("models/") }
            ProviderKind.ANTHROPIC -> ids(
                "data",
                client.getJson("$base/v1/models", mapOf("x-api-key" to apiKey, "anthropic-version" to "2023-06-01")),
            )
            ProviderKind.A2A -> listOfNotNull(client.getJson("$base/.well-known/agent-card.json")["name"]?.jsonPrimitive?.contentOrNull)
            // The agent names itself in ACP `initialize`, which needs ai-elements-acp.
            ProviderKind.ACP -> emptyList()
        }.sorted()
    }

    private fun bearer(key: String) = mapOf("Authorization" to if (key.isBlank()) "" else "Bearer $key")

    companion object {
        const val DEFAULT_SYSTEM_PROMPT =
            "You are a helpful assistant in an Android app that renders GitHub-flavoured Markdown. " +
                "Use the available tools when they help. Answer in the user's language."

        /**
         * The public model APIs (and the offline demo agent), for [ProviderStore]. Apps add their
         * own agent servers: `ProviderStore(context, ProviderProfile.Presets + mine)`.
         */
        val Presets: List<ProviderProfile> = listOf(
            ProviderProfile("mock", "Offline demo", ProviderKind.MOCK, model = "mock-agent", builtIn = true),
            ProviderProfile("openai", "OpenAI", ProviderKind.OPENAI_RESPONSES, "https://api.openai.com/v1", "gpt-5", builtIn = true),
            ProviderProfile("deepseek", "DeepSeek", ProviderKind.OPENAI, "https://api.deepseek.com/v1", "deepseek-chat", builtIn = true),
            ProviderProfile("siliconflow", "硅基流动 (SiliconFlow)", ProviderKind.OPENAI, "https://api.siliconflow.cn/v1", "deepseek-ai/DeepSeek-V3", builtIn = true),
        )
    }
}

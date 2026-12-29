package dev.ai.elements.core.provider

import dev.ai.elements.core.agent.AgentTool
import dev.ai.elements.core.agent.ToolCallContext
import dev.ai.elements.core.agent.ToolResult
import dev.ai.elements.core.agent.runToolWithContent
import dev.ai.elements.core.agent.verifyDelivery
import dev.ai.elements.core.chat.ChatEvent
import dev.ai.elements.core.chat.ToolApprover
import java.security.MessageDigest
import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.FlowCollector
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject

/**
 * Trusted local storage only. [items] is the provider's exact continuation suffix, which
 * may include sensitive tool output and signed model content. Never edit or mix snapshots.
 * [calls] maps completed call IDs to tool names in the original execution.
 */
class ToolStepSnapshot(
    val step: Int,
    val calls: Map<String, String>,
    val items: JsonArray,
)

/**
 * Opt-in policy for the built-in direct model loops. Only consecutive independent reads
 * can overlap. Tools needing approval always wait for the preceding group. Each callback
 * runs at the producer, before a subsequent request can leave the client. Use a fresh
 * policy per collection. Scope [restore] and [save] by account, authorization and run as
 * well as the supplied request fingerprint. Do not restore untrusted snapshots.
 */
class ToolStepPolicy(
    readTools: Set<String>,
    internal val parallelism: Int = 2,
    internal val beforeBatch: suspend (Map<String, String>) -> Unit = {},
    internal val restore: suspend (String) -> ToolStepSnapshot? = { null },
    internal val save: suspend (String, ToolStepSnapshot) -> Unit = { _, _ -> },
) : AbstractCoroutineContextElement(Key) {
    companion object Key : CoroutineContext.Key<ToolStepPolicy>
    internal val reads = readTools.toSet()
    internal var background: BackgroundRead? = null
        private set

    /**
     * Allow one additional, potentially billable request while an independent read is pending.
     * The extra response can propose one different read. Early answers and writes are ignored.
     * Results return in call order and share the normal step limit. [mayStart] is checked
     * before the extra request. Use a fresh policy per collection with at least two workers.
     */
    fun withBackgroundReads(
        afterMillis: Long = 1_000,
        mayStart: suspend () -> Boolean = { true },
    ): ToolStepPolicy {
        require(afterMillis > 0 && parallelism >= 2)
        return ToolStepPolicy(reads, parallelism, beforeBatch, restore, save).also {
            it.background = BackgroundRead(afterMillis, mayStart)
        }
    }

    init {
        require(parallelism > 0 && reads.isNotEmpty() && reads.none { it.isBlank() })
    }
}

internal class BackgroundRead(val afterMillis: Long, val mayStart: suspend () -> Boolean)

/** Each provider builds both provisional and settled exchanges with its normal mapping. */
internal class ToolBatch(
    val calls: List<ToolInvocation>,
    val append: (MutableList<JsonElement>, List<ToolResult>) -> Unit,
)

internal class ToolInvocation(val id: String, val name: String, val arguments: String)

/** One model collection. Only a contiguous prefix of successful text-only reads can resume. */
internal class ToolSteps private constructor(
    private val policy: ToolStepPolicy?,
    private val key: String,
    private val offset: Int,
    private val tools: List<AgentTool>,
    private val approver: ToolApprover,
    restored: ToolStepSnapshot?,
) {
    val start = restored?.step ?: 0
    private val seen = restored?.calls?.toMutableMap() ?: mutableMapOf()
    @Volatile private var resumable = policy != null

    companion object {
        suspend fun begin(
            client: String, endpoint: String, model: String, instructions: String,
            tools: List<AgentTool>, approver: ToolApprover, input: MutableList<JsonElement>,
            enabled: Boolean = true,
        ): ToolSteps {
            val policy = currentCoroutineContext()[ToolStepPolicy]?.takeIf { enabled && ToolCallContext.current() == null }
                ?: return ToolSteps(null, "", input.size, tools, approver, null)
            val digest = MessageDigest.getInstance("SHA-256")
            fun field(value: String) {
                val bytes = value.encodeToByteArray()
                digest.update("${bytes.size}:".encodeToByteArray())
                digest.update(bytes)
            }
            field(client)
            field(endpoint)
            field(model)
            field(instructions)
            field(JsonArray(input).toString())
            for (tool in tools) {
                field(tool.name)
                field(tool.source.orEmpty())
                field(tool.description)
                field(tool.parameters.toString())
                field(tool.requiresApproval.toString())
                field((tool.name in policy.reads).toString())
            }
            val key = digest.digest().joinToString("") { "%02x".format(it) }
            val previous = policy.restore(key)
            val offset = input.size
            if (previous != null) {
                require(previous.step > 0 && previous.step - 1 <= previous.calls.size && previous.calls.keys.none { it.isBlank() })
                require(previous.items.isNotEmpty() && previous.items.all { it is JsonObject })
                require(previous.calls.values.all { name ->
                    name in policy.reads && tools.singleOrNull { it.name == name }?.requiresApproval == false
                })
                input.addAll(previous.items)
            }
            return ToolSteps(policy, key, offset, tools, approver, previous)
        }
    }

    private fun independent(call: ToolInvocation): Boolean =
        policy != null && call.name in policy.reads &&
            tools.singleOrNull { it.name == call.name }?.requiresApproval == false

    private suspend fun admit(calls: List<ToolInvocation>) {
        if (policy == null) return
        val batch = calls.associate { it.id to it.name }
        check(batch.size == calls.size && batch.keys.none { it.isBlank() || it in seen }) {
            "Ambiguous tool call identity."
        }
        policy.beforeBatch(batch)
        seen.putAll(batch)
    }

    suspend fun loop(
        collector: FlowCollector<ChatEvent>,
        model: String,
        input: MutableList<JsonElement>,
        maxSteps: Int,
        request: suspend FlowCollector<ChatEvent>.(JsonArray, Int) -> ToolBatch,
    ) {
        var step = start
        var background = policy?.background?.takeIf { start == 0 }
        while (step < maxSteps) {
            val batch = collector.modelStep(model) { request(JsonArray(input), step) }
            if (batch.calls.isEmpty()) {
                collector.emit(ChatEvent.Finish)
                return
            }
            admit(batch.calls)
            val option = background
            // Leave room for the normal request that receives the real results.
            if (option != null && resumable && maxSteps - step >= 3 &&
                batch.calls.size == 1 && independent(batch.calls.single())
            ) {
                if (overlap(collector, input, batch, option) { provisional ->
                    modelStep(model) { request(provisional, step + 1) }
                }) {
                    background = null
                    step++
                }
            } else {
                batch.append(input, run(collector, batch.calls))
            }
            checkpoint(step, input)
            step++
        }
        collector.emit(ChatEvent.Error("Agent stopped after $maxSteps steps"))
    }

    /**
     * Keep the provisional exchange private to this request. The model can do useful
     * work while waiting, but only a response based on settled tool results may finish
     * the turn. A request failure cancels the read and never authorizes a retry.
     */
    private suspend fun overlap(
        collector: FlowCollector<ChatEvent>,
        input: MutableList<JsonElement>,
        first: ToolBatch,
        option: BackgroundRead,
        request: suspend FlowCollector<ChatEvent>.(JsonArray) -> ToolBatch,
    ): Boolean {
        var requested = false
        channelFlow<ChatEvent> {
            val sink = FlowCollector<ChatEvent> { send(it) }
            val work = async(start = CoroutineStart.UNDISPATCHED) { run(sink, first.calls) }
            // A policy or loop stop uses CancellationException. Propagate it immediately
            // even if this producer is blocked in a streaming HTTP read.
            work.invokeOnCompletion { if (it is CancellationException) cancel(it) }
            val quick = withTimeoutOrNull(option.afterMillis) { work.await() }
            var additional: Pair<ToolBatch, List<ToolResult>>? = null
            if (quick == null && !work.isCompleted && resumable && option.mayStart() && !work.isCompleted) {
                val provisional = input.toMutableList()
                val notice = "This read is pending. Request one different independent read if useful. " +
                    "Do not repeat the pending call or request changes. The actual result will follow."
                first.append(provisional, listOf(ToolResult(notice)))
                var text = false
                val probe = FlowCollector<ChatEvent> { event ->
                    when (event) {
                        is ChatEvent.Usage -> send(event)
                        is ChatEvent.Error -> error("Background model request failed.")
                        is ChatEvent.TextDelta -> if (event.delta.isNotBlank()) text = true
                        else -> Unit
                    }
                }
                requested = true
                val more = probe.request(JsonArray(provisional))
                val candidate = more.calls.singleOrNull()
                if (!text && candidate != null && resumable && allowedFollowUp(first.calls.single(), candidate)) {
                    admit(more.calls)
                    additional = more to run(sink, more.calls)
                }
            }
            first.append(input, quick ?: work.await())
            additional?.let { (batch, outputs) -> batch.append(input, outputs) }
        }.collect { verifyDelivery(); collector.emit(it) }
        return requested
    }

    private fun allowedFollowUp(first: ToolInvocation, next: ToolInvocation): Boolean {
        if (next.id.isBlank() || next.id in seen || !independent(next)) return false
        fun args(call: ToolInvocation) = runCatching {
            Json.parseToJsonElement(call.arguments.ifBlank { "{}" }) as? JsonObject
        }.getOrNull()
        val nextArgs = args(next) ?: return false
        return first.name != next.name || args(first) != nextArgs
    }

    private suspend fun run(collector: FlowCollector<ChatEvent>, calls: List<ToolInvocation>): List<ToolResult> {
        suspend fun FlowCollector<ChatEvent>.execute(call: ToolInvocation) =
            runToolWithContent(tools, approver, call.id, call.name, call.arguments)
        if (policy == null) return calls.map { collector.execute(it) }
        val eligible = calls.map(::independent)
        if (eligible.any { !it }) resumable = false
        val relay = FlowCollector<ChatEvent> { event ->
            if (event !is ChatEvent.ToolInputAvailable && event !is ChatEvent.ToolOutput) resumable = false
            collector.emit(event)
        }
        val results = mutableListOf<ToolResult>()
        while (results.size < calls.size) {
            currentCoroutineContext().ensureActive()
            val from = results.size
            var end = from
            while (end < calls.size && end - from < policy.parallelism && eligible[end]) end++
            if (end - from < 2) {
                results += relay.execute(calls[from])
            } else {
                // Workers never emit into a foreign Flow collector. A failed or cancelled
                // worker aborts the entire group, including siblings waiting in a tool.
                var ordered: List<ToolResult>? = null
                channelFlow<ChatEvent> {
                    val sink = FlowCollector<ChatEvent> { send(it) }
                    ordered = calls.subList(from, end).map { call -> async { sink.execute(call) } }.awaitAll()
                }.collect { verifyDelivery(); relay.emit(it) }
                results += checkNotNull(ordered)
            }
        }
        return results
    }

    suspend fun checkpoint(step: Int, input: List<JsonElement>) {
        if (!resumable || policy == null) return
        currentCoroutineContext().ensureActive()
        verifyDelivery()
        policy.save(key, ToolStepSnapshot(step + 1, seen.toMap(), JsonArray(input.drop(offset))))
    }
}

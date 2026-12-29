package dev.ai.elements.core.provider

import dev.ai.elements.core.agent.DeliveryCheck
import dev.ai.elements.core.chat.ChatEvent
import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.FlowCollector

/**
 * Per-request usage reported by a direct model backend.
 *
 * [usageReported] distinguishes an absent usage object (`false`, token counts `null`) from an
 * explicit zero reported by the provider (`true`, count `0L`). Breakdown fields
 * ([cachedInputTokens], [cacheCreationInputTokens], [reasoningTokens]) are never added on top of
 * [inputTokens] or [outputTokens] by the observer; each reflects what the provider reported.
 * [valid] is `false` if any reported count was negative or overflowed [Long.MAX_VALUE].
 */
data class ModelUsage(
    val inputTokens: Long? = null,
    val outputTokens: Long? = null,
    val cachedInputTokens: Long? = null,
    val cacheCreationInputTokens: Long? = null,
    val reasoningTokens: Long? = null,
    val usageReported: Boolean = false,
    val valid: Boolean = true,
)

/**
 * Per-request hook for the five built-in direct model loops. Install with Flow.flowOn.
 * [begin] runs before each model step, including continuations after tools. Its returned
 * function receives the sum of reported input and output tokens before tool execution.
 * Zero can mean missing usage on the legacy constructor; use [detailed] to distinguish absent
 * usage from explicit zero and to inspect cache/reasoning token breakdowns. A negative count
 * signals invalid usage. If the request fails or is interrupted the function may never run.
 * Throw from either hook to stop the loop. This tracks logical requests. Use a transport
 * without retries or redirects for budgeting.
 */
class ModelRequestObserver private constructor(
    internal val begin: suspend (model: String) -> suspend (inputTokens: Long, outputTokens: Long) -> Unit,
    internal val beginDetailed: (suspend (model: String) -> suspend (ModelUsage) -> Unit)?,
) : AbstractCoroutineContextElement(Key) {
    constructor(
        begin: suspend (model: String) -> suspend (inputTokens: Long, outputTokens: Long) -> Unit,
    ) : this(begin, null)

    companion object Key : CoroutineContext.Key<ModelRequestObserver> {
        /** Create an observer that receives [ModelUsage] with explicit presence and cache details. */
        fun detailed(
            begin: suspend (model: String) -> suspend (ModelUsage) -> Unit,
        ): ModelRequestObserver = ModelRequestObserver(
            begin = { _ -> { _, _ -> } },
            beginDetailed = begin,
        )
    }
}

/** Accumulates provider usage within a single logical model request without double-counting. */
internal class UsageAccumulator {
    var usageReported = false
        private set
    private var input: Long? = null
    private var output: Long? = null
    private var cachedInput: Long? = null
    private var cacheCreationInput: Long? = null
    private var reasoning: Long? = null
    private var inputValid = true
    private var outputValid = true
    private var detailsValid = true

    fun record(
        inputTokens: Long? = null,
        outputTokens: Long? = null,
        cachedInputTokens: Long? = null,
        cacheCreationInputTokens: Long? = null,
        reasoningTokens: Long? = null,
    ) {
        usageReported = true
        if (inputTokens != null) {
            val next = sumNonNegative(input, inputTokens)
            if (next == null) inputValid = false else input = next
        }
        if (outputTokens != null) {
            val next = sumNonNegative(output, outputTokens)
            if (next == null) outputValid = false else output = next
        }
        if (cachedInputTokens != null) {
            val next = sumNonNegative(cachedInput, cachedInputTokens)
            if (next == null) detailsValid = false else cachedInput = next
        }
        if (cacheCreationInputTokens != null) {
            val next = sumNonNegative(cacheCreationInput, cacheCreationInputTokens)
            if (next == null) detailsValid = false else cacheCreationInput = next
        }
        if (reasoningTokens != null) {
            val next = sumNonNegative(reasoning, reasoningTokens)
            if (next == null) detailsValid = false else reasoning = next
        }
    }

    fun snapshot(): ModelUsage = ModelUsage(
        inputTokens = if (inputValid) input else null,
        outputTokens = if (outputValid) output else null,
        cachedInputTokens = if (detailsValid) cachedInput else null,
        cacheCreationInputTokens = if (detailsValid) cacheCreationInput else null,
        reasoningTokens = if (detailsValid) reasoning else null,
        usageReported = usageReported,
        valid = inputValid && outputValid && detailsValid,
    )

    fun legacyPair(): Pair<Long, Long> {
        val legacyInput = if (!inputValid) -1L else input ?: 0L
        val legacyOutput = if (!outputValid) -1L else output ?: 0L
        return legacyInput to legacyOutput
    }

    private fun sumNonNegative(current: Long?, delta: Long): Long? {
        if (delta < 0L) return null
        val base = current ?: 0L
        return if (base > Long.MAX_VALUE - delta) null else base + delta
    }
}

internal class UsageCollector(
    private val delegate: FlowCollector<ChatEvent>,
    val usage: UsageAccumulator,
) : FlowCollector<ChatEvent> by delegate

/** Record explicit usage from a direct provider without changing [ChatEvent.Usage]. */
internal fun FlowCollector<ChatEvent>.recordUsage(
    inputTokens: Long? = null,
    outputTokens: Long? = null,
    cachedInputTokens: Long? = null,
    cacheCreationInputTokens: Long? = null,
    reasoningTokens: Long? = null,
) {
    if (this is UsageCollector) {
        usage.record(
            inputTokens = inputTokens,
            outputTokens = outputTokens,
            cachedInputTokens = cachedInputTokens,
            cacheCreationInputTokens = cacheCreationInputTokens,
            reasoningTokens = reasoningTokens,
        )
    }
}

/** Count at the producer. Downstream collection may lag a whole tool step behind. */
internal suspend fun <T> FlowCollector<ChatEvent>.modelStep(
    model: String,
    request: suspend FlowCollector<ChatEvent>.() -> T,
): T {
    val context = currentCoroutineContext()
    context[DeliveryCheck]?.verify()
    val observer = context[ModelRequestObserver] ?: return request()
    context.ensureActive()
    val completeDetailed = observer.beginDetailed?.invoke(model)
    val complete = if (completeDetailed == null) observer.begin(model) else null
    context.ensureActive()
    context[DeliveryCheck]?.verify()
    val direct = UsageAccumulator()
    val fallback = UsageAccumulator()
    val events = FlowCollector<ChatEvent> { event ->
        if (event is ChatEvent.Usage) {
            fallback.record(inputTokens = event.inputTokens.toLong(), outputTokens = event.outputTokens.toLong())
        }
        emit(event)
    }
    val collector = UsageCollector(events, direct)
    val result = collector.request()
    val resolved = if (direct.usageReported) direct else fallback
    if (completeDetailed != null) {
        completeDetailed(resolved.snapshot())
    } else {
        val (input, output) = resolved.legacyPair()
        complete!!.invoke(input, output)
    }
    return result
}

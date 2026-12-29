package dev.ai.elements.core.agent

import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext
import kotlinx.serialization.json.JsonObject

/**
 * Optional per-run hook for [runTool] and [runToolWithContent]. Install with Flow.flowOn.
 * Called after reporting the final output or error, before returning control to the model.
 * Only actual executions count. Arguments reflect approval edits. Denials, cancellation,
 * invalid inputs and provider-executed calls do not trigger the hook.
 *
 * The trusted host sees potentially sensitive values. Never log them. The callback may run
 * concurrently, and throwing here terminates the loop instead of reporting another tool error.
 */
class ToolResultObserver(
    internal val onResult: (name: String, arguments: JsonObject, result: ToolResult, failed: Boolean) -> Unit,
) : AbstractCoroutineContextElement(Key) {
    companion object Key : CoroutineContext.Key<ToolResultObserver>
}

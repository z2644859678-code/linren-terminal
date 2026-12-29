package com.linren.terminal

import dev.ai.elements.core.chat.ChatBackend
import dev.ai.elements.core.chat.ChatBackendException
import dev.ai.elements.core.chat.ChatEvent
import dev.ai.elements.core.chat.InputRequest
import dev.ai.elements.core.chat.InputResponse
import dev.ai.elements.core.chat.ToolApprover
import dev.ai.elements.core.model.ApprovalAnswers
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.core.model.ToolCategory
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

// 断线续传最大重试次数（约数分钟）：切后台/切网恢复期间自动挂回任务事件流
private const val MAX_ATTACH_ATTEMPTS = 30

/** 一次原生对话里的会话状态：linren taskId、文本段/工具卡的编号。 */
class LinrenSession(val cfg: LinrenConfig) {
    var taskId: String? = null

    /** 下一轮 /api/ai/chat 要携带的附件（name/rel/dest/size）；构建请求体时取走一次。 */
    var pendingAttachments: JSONArray? = null

    /** 下一轮带「已确认修复预览」标记（一次性）：预览检测到问题后用户点确认才置真。 */
    var pendingPreviewFix: Boolean = false

    /** 设置页「命令超时」读取器：每次请求现取，改设置后下一轮立即生效（0=后端默认）。 */
    var execTimeoutProvider: (() -> Int)? = null

    /** 任务生命周期回调：开始真实任务时给出 taskId，任务完成时给 null（用于重启恢复/暂停续跑）。 */
    var onTaskId: ((String?) -> Unit)? = null

    /** 任务因暂停/失败收尾（断点保留在磁盘）：通知界面刷新恢复条，显示「继续」。 */
    var onTaskSettled: ((String) -> Unit)? = null

    /** 后端准备/合并好预览（workspace.preview_html / workspace.combine）时回调：dir, file, title, 缺失资源。 */
    var onPreview: ((String, String, String, List<String>) -> Unit)? = null

    /**
     * AI 后台执行命令/工具时实时镜像到命令框（只读展示）。
     * kind: "cmd"（命令行）/ "out"（输出）/ "err"（失败输出）/ "dim"（状态脚注）。
     * 回调发生在 SSE 读取线程，UI 侧需要自己切回主线程更新。
     */
    var onCmdLog: ((kind: String, text: String) -> Unit)? = null

    internal fun takeAttachments(): JSONArray {
        val a = pendingAttachments ?: JSONArray()
        pendingAttachments = null
        return a
    }

    internal var lastState: String = ""
    internal var currentTextId: String? = null
    internal var currentReasoningId: String? = null
    internal var reasoningSeq = 0
    internal var textSeq = 0
    internal var toolSeq = 0
    internal val stepToolIds = HashMap<Int, String>()
    internal var pendingApprovalToolId: String? = null
    internal var pendingPlanToolId: String? = null
    internal var emittedAny = false

    /** 任务进度卡：phase → 展示文本，按出现顺序累计；percent 为最近一次进度。 */
    internal val progressPhases = LinkedHashMap<String, String>()
    internal var lastProgressPercent = 0
    internal var lastProgressPhase: String? = null
    internal var progressEmitted = false
    internal var progressFinished = false

    /** 产物卡去重：dest/rel；序号用于生成唯一的 DataPart id。 */
    internal val artifactKeys = HashSet<String>()
    internal var artifactSeq = 0

    internal fun resetTurn() {
        currentTextId = null
        currentReasoningId = null
        reasoningSeq = 0
        textSeq = 0
        toolSeq = 0
        stepToolIds.clear()
        pendingApprovalToolId = null
        pendingPlanToolId = null
        emittedAny = false
        lastState = ""
        progressPhases.clear()
        lastProgressPercent = 0
        lastProgressPhase = null
        progressEmitted = false
        progressFinished = false
        artifactKeys.clear()
        artifactSeq = 0
    }

    internal fun newTaskId(): String =
        "ai_" + System.currentTimeMillis().toString(36) + "_" + UUID.randomUUID().toString().replace("-", "").take(6)
}

/**
 * 把 linren 的 `/api/ai/ 下的接口` SSE 协议翻译成 ai-elements 的 [ChatEvent] 流。
 *
 * 两条链路的控制方向相反，这里做的是中间层：
 * - linren 每轮一个 HTTP 流；审批/提问/计划确认会让**当前流结束**，客户端再 POST 另一个端点续跑。
 * - ai-elements 的 [ChatBackend] 期望同一条 [Flow] 里发完「工具卡 → 审批 → 结果 → 后续文本」，
 *   审批用挂起的 [ToolApprover] 等 UI 回话。
 * 所以 [stream] 里用循环：第一段走 /api/ai/chat，遇到 approval / question / plan 就挂起等用户决定，
 * 然后换 /api/ai/approve 或 /api/ai/answer 续读，emit 出去的仍是同一个助手消息。
 */
class LinrenChatBackend(
    private val session: LinrenSession,
    private val approver: ToolApprover,
) : ChatBackend {

    override fun stream(history: List<Message>): Flow<ChatEvent> = channelFlow {
        val cfg = session.cfg
        val prompt = lastUserText(history)
        if (prompt.isBlank()) throw ChatBackendException("没有可发送的内容")
        if (cfg.apiKey.isBlank()) {
            throw ChatBackendException("还没配置 API Key：请先在「设置 → AI 与模型配置」里填写")
        }
        if (cfg.model.isBlank()) {
            throw ChatBackendException("还没选择模型：请先在「设置 → AI 与模型配置」里选择模型")
        }

        val attachments = session.takeAttachments()
        val previewFix = session.pendingPreviewFix
        session.pendingPreviewFix = false
        val taskId = session.newTaskId()
        session.taskId = taskId
        session.resetTurn()
        runCatching { session.onTaskId?.invoke(taskId) }
        // 任务运行期持有后台保活锁并更新通知：应用切后台不会停
        LinrenKeepAlive.begin(taskId)

        // 用 channelFlow + send：SSE 的阻塞读在 Dispatchers.IO 上，普通 flow 的 emit 跨调度器会触发 Flow invariant
        val out: suspend (ChatEvent) -> Unit = { event -> send(event) }
        var path = "/api/ai/chat"
        var body = chatBody(cfg, taskId, prompt, attachments, previewFix)
        // 事件序号：同一段事件环内每条事件带递增 seq；断线后按 seq+1 续读，避免重复文本/工具卡
        var lastSeq = -1
        var attachMode = false
        var attachFailures = 0

        try {
            while (true) {
                var next: LinrenSse.Redirect? = null
                var sawDone = false
                var transport: ChatBackendException? = null
                val onEvent: suspend (JSONObject) -> Boolean = { ev ->
                    val seq = ev.optInt("seq", -1)
                    if (seq >= 0 && seq > lastSeq) lastSeq = seq
                    if (ev.optString("type") == "done") sawDone = true
                    val redirect = handle(ev, taskId, out)
                    if (redirect != null) {
                        next = redirect
                        false
                    } else {
                        true
                    }
                }
                try {
                    if (attachMode) {
                        // 挂回后台任务事件流（切后台/断网恢复）：从上次收到的 seq+1 继续读
                        LinrenSse.stream(
                            cfg,
                            "/api/ai/task/$taskId/stream",
                            JSONObject().apply {
                                put("taskId", taskId)
                                put("since", maxOf(0, lastSeq + 1))
                            },
                            onEvent,
                        )
                    } else {
                        LinrenSse.stream(cfg, path, body, onEvent)
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: ChatBackendException) {
                    // 明确的 HTTP 业务错误（4xx/5xx）直接抛出；连接类错误交给续传逻辑处理
                    if (e.statusCode != null) throw e
                    transport = e
                }
                val redirect = next
                if (redirect != null) {
                    // 审批 / 回答 / 计划确认：换端点续跑下一段，新一轮事件环从 seq 0 开始
                    path = redirect.path
                    body = redirect.body
                    attachMode = false
                    lastSeq = -1
                    attachFailures = 0
                    continue
                }
                if (sawDone) break
                // 流没收到 done 就断了：任务还在后台线程里跑，自动续读而不是当成结束
                if (transport == null) transport = ChatBackendException("连接已中断，正在续传…")
                attachFailures++
                if (attachFailures > MAX_ATTACH_ATTEMPTS) throw transport
                delay(minOf(5000L, 1000L * attachFailures))
                attachMode = true
            }
            finishProgress(out)
            // 计划确认后到整轮结束前，计划卡保持“执行中”，结束时再收尾
            session.pendingPlanToolId?.let { id ->
                session.pendingPlanToolId = null
                emitTool(out, ChatEvent.ToolOutput(id, "已确认，计划执行结束"))
            }
            // 允许审批后，若后端这段流没有再回 cmd_log（极少见），把审批卡从等待态收尾
            session.pendingApprovalToolId?.let { id ->
                session.pendingApprovalToolId = null
                emitTool(out, ChatEvent.ToolOutput(id, "已允许，执行结束（无命令输出）"))
            }
            if (!session.emittedAny) {
                // 空回复会被 ChatController 判成错误，给一句占位文本让这一轮正常收尾；
                // 但后端明确失败/取消时要把原因报出来，不能伪装成成功
                when (session.lastState) {
                    "FAILED" -> throw ChatBackendException("AI 请求失败，未返回内容，请重试")
                    "CANCELLED" -> throw ChatBackendException("任务已取消，未返回内容")
                    else -> appendText(out, "（本次没有返回内容）")
                }
            }
            out(ChatEvent.Finish)
            // 只有真正完成（DONE 等）才清恢复点；暂停/失败保留 pendingTaskId，界面出现「继续」从断点续跑
            val finalState = session.lastState
            if (finalState == "CANCELLED" || finalState == "FAILED") {
                runCatching { session.onTaskSettled?.invoke(taskId) }
            } else {
                runCatching { session.onTaskId?.invoke(null) }
            }
            LinrenKeepAlive.end()
        } catch (e: CancellationException) {
            // 用户点了停止：让本机后端也把任务停掉（杀掉正在跑的命令）
            withContext(NonCancellable) {
                runCatching {
                    LinrenSse.postJson(cfg, "/api/ai/task/$taskId/cancel", JSONObject().put("taskId", taskId))
                }
            }
            // 暂停/取消：保留 pendingTaskId，界面据此显示「继续」从断点续跑
            runCatching { session.onTaskSettled?.invoke(taskId) }
            LinrenKeepAlive.end()
            throw e
        } catch (e: Throwable) {
            // 失败：同样保留 pendingTaskId，可热调上限/预算后从断点续跑
            runCatching { session.onTaskSettled?.invoke(taskId) }
            LinrenKeepAlive.end()
            throw e
        }
    }

    private suspend fun handle(
        ev: JSONObject,
        taskId: String,
        emit: suspend (ChatEvent) -> Unit,
    ): LinrenSse.Redirect? {
        return when (ev.optString("type")) {
            "text" -> {
                val chunk = ev.optString("chunk")
                if (chunk.isNotEmpty()) appendText(emit, chunk)
                null
            }
            "reasoning" -> {
                // 思考模式（DeepSeek 等）正文前的思考增量：实时展示，避免长时间「什么都没输出」
                val chunk = ev.optString("chunk")
                if (chunk.isNotEmpty()) appendReasoning(emit, chunk)
                null
            }
            "cmd_log" -> {
                handleCmdLog(ev, emit)
                null
            }
            "approval" -> handleApproval(ev, taskId, emit)
            "question" -> handleQuestion(ev, taskId, emit)
            "plan" -> handlePlan(ev, taskId, emit)
            "progress" -> {
                handleProgress(ev, emit)
                null
            }
            "artifacts" -> {
                handleArtifacts(ev, emit)
                null
            }
            "artifact" -> {
                val rel = ev.optString("rel")
                emitArtifact(
                    emit = emit,
                    rel = rel,
                    dest = ev.optString("dest").ifBlank { "work" },
                    name = ev.optString("name"),
                    size = ev.optLong("size", 0),
                    kind = ev.optString("kind").ifBlank { "file" },
                )
                null
            }
            "preview" -> {
                // 后端生成/合并好预览后自动打开预览页（直接可测，无需再点产物卡）
                val pdir = ev.optString("previewDir").trimEnd('/').substringAfterLast('/')
                val file = ev.optString("entry").ifBlank { "index.html" }.trimStart('/')
                val missing = ArrayList<String>()
                ev.optJSONArray("missingAssets")?.let { arr ->
                    for (i in 0 until arr.length()) {
                        val x = arr.optString(i)
                        if (x.isNotBlank()) missing.add(x)
                    }
                }
                if (pdir.isNotBlank() && file.isNotBlank()) {
                    session.onPreview?.invoke(pdir, file, file.substringAfterLast('/'), missing)
                }
                null
            }
            "error" -> {
                val message = ev.optString("message").ifBlank { ev.optString("code").ifBlank { "AI 请求失败" } }
                session.pendingApprovalToolId?.let { id ->
                    session.pendingApprovalToolId = null
                    emitTool(emit, ChatEvent.ToolError(id, message))
                }
                session.pendingPlanToolId?.let { id ->
                    session.pendingPlanToolId = null
                    emitTool(emit, ChatEvent.ToolError(id, message))
                }
                session.emittedAny = true
                emit(ChatEvent.Error(message))
                null
            }
            "done" -> {
                val state = ev.optString("state")
                session.lastState = state
                // 终态（不再等用户）时把进度卡收尾，避免历史卡片一直转圈
                if (state != "WAITING_ANSWER" && state != "WAITING_INPUT") finishProgress(emit)
                null
            }
            // meta 只影响展示层
            else -> null
        }
    }

    // ---------------------------------------------------------------- 文本

    private suspend fun appendText(emit: suspend (ChatEvent) -> Unit, chunk: String) {
        val id = session.currentTextId ?: "t${++session.textSeq}".also {
            session.currentTextId = it
        }
        session.emittedAny = true
        emit(ChatEvent.TextDelta(id, chunk))
    }

    private suspend fun appendReasoning(emit: suspend (ChatEvent) -> Unit, chunk: String) {
        val id = session.currentReasoningId ?: "r${++session.reasoningSeq}".also {
            session.currentReasoningId = it
        }
        session.emittedAny = true
        emit(ChatEvent.ReasoningDelta(id, chunk))
    }

    /** 工具卡等非文本内容会打断当前文本段，之后到来的 text 另起一段，保持顺序。 */
    private suspend fun emitTool(emit: suspend (ChatEvent) -> Unit, event: ChatEvent) {
        session.currentTextId = null
        session.emittedAny = true
        emit(event)
    }

    // ---------------------------------------------------------------- 命令执行

    private suspend fun handleCmdLog(ev: JSONObject, emit: suspend (ChatEvent) -> Unit) {
        val phase = ev.optString("phase")
        val step = ev.optInt("step", 0)
        val cmd = ev.optString("cmd")
        val desc = ev.optString("desc").takeIf { it.isNotBlank() }
        val tool = ev.optString("tool").trim()
        val structured = tool.isNotEmpty() && tool != "exec"
        val mirror = session.onCmdLog
        if (phase == "running") {
            // 长命令心跳：只更新当前工具卡的进度文案（preliminary 输出），不改已有文本段
            val id = session.stepToolIds[step] ?: return
            val elapsed = ev.optInt("elapsedSec", 0)
            emit(ChatEvent.ToolOutput(id, "运行中… 已持续 ${elapsed}s", preliminary = true))
            return
        }
        if (phase == "start") {
            // 只读命令框实时镜像：AI 在后台跑什么命令，这里同步看到什么
            mirror?.invoke("cmd", "$ $cmd")
            // 允许审批后后端执行的第一条命令就是被批准的那条：不再新建一张重复卡，
            // 把这个 step 指回审批卡，后续 end 会把输出写回同一张卡。
            val approvedId = session.pendingApprovalToolId
            if (approvedId != null) {
                session.pendingApprovalToolId = null
                session.stepToolIds[step] = approvedId
                return
            }
            val id = "cmd-$step-${++session.toolSeq}"
            session.stepToolIds[step] = id
            val input = JSONObject().apply {
                put("cmd", cmd)
                if (desc != null) put("purpose", desc)
            }
            // 结构化工具（workspace.list / plugin.invoke 等）卡头显示工具名，命令标题只作说明；
            // shell 命令仍用 desc（人类可读的用途）作标题
            val cardName = if (structured) tool else "exec"
            val cardTitle = if (structured) cmd.ifBlank { tool } else desc
            emitTool(emit, ChatEvent.ToolInputStart(id, cardName, title = cardTitle))
            emitTool(
                emit,
                ChatEvent.ToolInputAvailable(
                    id = id,
                    name = cardName,
                    input = input.toString(),
                    title = cardTitle,
                    category = categoryOf(cardName),
                ),
            )
            return
        }
        // phase == "end"
        val approvalToolId = session.pendingApprovalToolId
        if (approvalToolId != null) session.pendingApprovalToolId = null
        var id = approvalToolId ?: session.stepToolIds[step]
        if (id == null) {
            // 没有配对的 start（旧后端只发 end）：就地补建工具卡，避免这类执行卡整张丢失
            id = "cmd-$step-${++session.toolSeq}"
            session.stepToolIds[step] = id
            val cmdLabel = ev.optString("cmd").ifBlank { ev.optString("tool").ifBlank { "exec" } }
            val toolName = ev.optString("tool").ifBlank { "exec" }
            val input = JSONObject().put("cmd", cmdLabel)
            emitTool(emit, ChatEvent.ToolInputStart(id, toolName, title = cmdLabel))
            emitTool(
                emit,
                ChatEvent.ToolInputAvailable(
                    id = id,
                    name = toolName,
                    input = input.toString(),
                    title = cmdLabel,
                    category = categoryOf(toolName),
                ),
            )
        }
        val ok = ev.optBoolean("ok", true)
        val cancelled = ev.optBoolean("cancelled", false)
        val exitCode = if (ev.has("exitCode") && !ev.isNull("exitCode")) ev.optInt("exitCode") else null
        val durationMs = ev.optLong("durationMs", 0)
        val output = ev.optString("output").ifBlank { ev.optString("summary") }
        if (mirror != null) {
            val body = output.trimEnd()
            if (body.isNotEmpty()) {
                val lines = body.split('\n')
                val shown = if (lines.size > 200) lines.take(200) + "…（输出过长，仅显示前 200 行）" else lines
                mirror.invoke(if (ok) "out" else "err", shown.joinToString("\n"))
            } else if (!ok) {
                mirror.invoke("err", "（无输出）")
            }
            val footer = when {
                cancelled -> "# 已取消"
                !ok -> "# 失败 · exit=${exitCode ?: "?"}" + if (durationMs > 0) " · ${durationMs}ms" else ""
                else -> "# 完成" + if (durationMs > 0) " · ${durationMs}ms" else ""
            }
            mirror.invoke("dim", footer)
        }
        val header = buildString {
            when {
                cancelled -> append("[已取消]\n")
                !ok -> append("exit=${exitCode ?: "?"}\n")
            }
            if (durationMs > 0) append("[用时 ${durationMs}ms]\n")
        }
        emitTool(emit, ChatEvent.ToolOutput(id, (header + output).trim().ifEmpty { "（无输出）" }))
    }

    // ---------------------------------------------------------------- 审批（L2 高风险命令 / 结构化工具）

    private suspend fun handleApproval(
        ev: JSONObject,
        taskId: String,
        emit: suspend (ChatEvent) -> Unit,
    ): LinrenSse.Redirect {
        val approvalId = ev.optString("approvalId").ifBlank { "approval-${++session.toolSeq}" }
        val toolName = ev.optString("toolName").ifBlank { "exec" }
        val cmd = ev.optString("cmd")
        val purpose = ev.optString("purpose").ifBlank { ev.optString("desc") }
        val argsHash = ev.optString("argsHash")
        val allowEdit = ev.optBoolean("allowEdit", toolName == "exec")
        val input = runCatching {
            JSONObject(ev.optString("args").ifBlank { "{}" })
        }.getOrElse { JSONObject() }.apply {
            if (toolName == "exec" && optString("cmd").isBlank()) put("cmd", cmd)
            if (purpose.isNotBlank() && !has("purpose")) put("purpose", purpose)
        }

        emitTool(emit, ChatEvent.ToolInputStart(approvalId, toolName, title = purpose.takeIf { it.isNotBlank() }))
        emitTool(
            emit,
            ChatEvent.ToolInputAvailable(
                id = approvalId,
                name = toolName,
                input = input.toString(),
                title = purpose.takeIf { it.isNotBlank() },
                category = categoryOf(toolName),
            ),
        )
        emitTool(
            emit,
            ChatEvent.ToolApprovalRequest(approvalId, ApprovalAnswers(reason = true, editInput = allowEdit)),
        )

        // 审批事件与拒绝流里的 cmd_log(end) 共用同一个 step：先把这个 step 绑到审批卡，
        // 拒绝时那条 end 才会回到审批卡（其状态为 OUTPUT_DENIED 时不会被覆盖），
        // 而不是去覆盖上一条命令的输出。
        session.stepToolIds[ev.optInt("step", 0)] = approvalId

        val decision = approver.decide(approvalId)
        val body = JSONObject().apply {
            put("taskId", taskId)
            put("approvalId", approvalId)
            put("argsHash", argsHash)
        }
        if (decision.approved) {
            val editedCmd = decision.editedInput?.let { editedCmdOf(it) }
            emitTool(emit, ChatEvent.ToolApproved(approvalId))
            session.pendingApprovalToolId = approvalId
            if (editedCmd != null && allowEdit) {
                body.put("decision", "edit")
                body.put("cmd", editedCmd)
            } else {
                body.put("decision", "allow")
            }
        } else {
            emitTool(emit, ChatEvent.ToolDenied(approvalId, decision.reason ?: "用户拒绝执行"))
            body.put("decision", "reject")
            // 等待审批时用户直接在输入框敲的话：作为拒绝原因交给后端，让模型立刻按新指示继续，
            // 并且写入对话记录，回看时能看到自己说过什么。
            val note = decision.reason?.trim().orEmpty()
            if (note.isNotEmpty()) {
                body.put("reason", note.take(2000))
                appendText(emit, "\n\n> 你的指示：${note.replace("\n", " ").take(200)}\n\n")
            }
        }
        return LinrenSse.Redirect("/api/ai/approve", body)
    }

    private fun editedCmdOf(input: JsonObject): String? =
        (input["cmd"] as? JsonPrimitive)?.contentOrNull?.trim()?.takeIf { it.isNotEmpty() }

    // ---------------------------------------------------------------- 提问（ask_user）

    private suspend fun handleQuestion(
        ev: JSONObject,
        taskId: String,
        emit: suspend (ChatEvent) -> Unit,
    ): LinrenSse.Redirect {
        val primary = ev.optString("question").ifBlank { "请补充信息" }
        // 新版事件带 questions[]；旧版只有 options[]，这里兜底成一道单选
        val questions = ev.optJSONArray("questions")?.takeIf { it.length() > 0 }
            ?: JSONArray().apply {
                val options = ev.optJSONArray("options")
                if (options != null && options.length() > 0) {
                    put(JSONObject().apply {
                        put("id", "q1")
                        put("question", primary)
                        put("options", options)
                        put("selection_type", "single")
                    })
                }
            }
        val id = "ask-$taskId-${++session.toolSeq}"

        // 问题也写进正文：表单答完就消失，对话记录里还留着问过什么
        appendText(emit, "\n\n**需要你确认**：$primary\n")

        val schema = runCatching {
            Json.parseToJsonElement(questionSchema(questions, primary).toString()) as JsonObject
        }.getOrNull()
        val response = approver.input(InputRequest(id = id, message = primary, schema = schema))

        val answers = JSONObject()
        val freeText: String = when (response) {
            is InputResponse.Accept -> {
                val content = response.content
                // 输入框里直接打的话：不挑选项、不走表单，整句作为自由回答。
                val free = (content?.get("__free") as? JsonPrimitive)?.contentOrNull?.trim()
                if (!free.isNullOrEmpty()) {
                    // 多问题没有逐项作答时用 "_" 表示整段补充；单问题直接用 answer 文本
                    if (questions.length() > 1) answers.put("_", free)
                    free
                } else {
                    if (content != null) {
                        runCatching { JSONObject(content.toString()) }.getOrNull()?.let { obj ->
                            for (key in obj.keys()) {
                                if (key == "__free") continue
                                val value = obj.opt(key) ?: continue
                                val text = when (value) {
                                    is JSONArray -> (0 until value.length()).map { value.opt(it).toString() }
                                        .filter { it.isNotBlank() }.joinToString("、")
                                    else -> value.toString()
                                }
                                if (text.isNotBlank()) answers.put(key, text)
                            }
                        }
                    }
                    if (questions.length() <= 1) {
                        answers.keys().asSequence().firstOrNull()?.let { k -> answers.optString(k) }.orEmpty()
                            .ifBlank { "（空回答）" }
                    } else {
                        questionLines(questions, answers)
                    }
                }
            }
            InputResponse.Decline -> "（用户选择暂不回答，已跳过此题，请按你的判断继续）"
            // 原生页只有「终止」会给出 Cancel：直接抛取消，交给外层 POST /task/<id>/cancel，
            // 不要先跑 /api/ai/answer 把任务又续起来
            InputResponse.Cancel -> throw CancellationException("用户已终止任务")
        }

        // 把用户的回答回写到对话记录里，便于回看当时选了什么/说了什么
        val echo = if (response is InputResponse.Decline) "（已跳过此题）" else freeText.replace("\n", " / ").take(200)
        appendText(emit, "\n\n> 你的回答：$echo\n\n")
        val body = JSONObject().apply {
            put("taskId", taskId)
            put("answer", freeText)
            put("answers", answers)
        }
        return LinrenSse.Redirect("/api/ai/answer", body)
    }

    private fun questionLines(questions: JSONArray, answers: JSONObject): String {
        val lines = ArrayList<String>()
        for (i in 0 until questions.length()) {
            val q = questions.optJSONObject(i) ?: continue
            val qid = q.optString("id").ifBlank { "q${i + 1}" }
            val value = answers.optString(qid)
            if (value.isNotBlank()) lines.add("${q.optString("question")} → $value")
        }
        return lines.joinToString("\n").ifBlank { "（空回答）" }
    }

    private fun questionSchema(questions: JSONArray, fallback: String): JSONObject {
        val props = JSONObject()
        val required = JSONArray()
        if (questions.length() == 0) {
            props.put("answer", JSONObject().put("type", "string").put("title", fallback))
            required.put("answer")
        } else {
            for (i in 0 until questions.length()) {
                val q = questions.optJSONObject(i) ?: continue
                val qid = q.optString("id").ifBlank { "q${i + 1}" }
                val label = q.optString("question").ifBlank { qid }
                val options = q.optJSONArray("options") ?: JSONArray()
                val selection = q.optString("selection_type").ifBlank { "text" }
                val prop = JSONObject().put("title", label)
                when {
                    selection == "multi" && options.length() > 0 -> {
                        prop.put("type", "array")
                        // SchemaField 看的是 items 里的 anyOf 判断能否"其他…"自由作答
                        prop.put(
                            "items",
                            JSONObject().put("type", "string").put("enum", enumOf(options))
                                .put("anyOf", JSONArray().put(JSONObject().put("type", "string"))),
                        )
                    }
                    selection == "single" && options.length() > 0 -> {
                        prop.put("type", "string")
                        prop.put("enum", enumOf(options))
                        prop.put("anyOf", JSONArray().put(JSONObject().put("type", "string")))
                    }
                    else -> prop.put("type", "string")
                }
                props.put(qid, prop)
                required.put(qid)
            }
        }
        return JSONObject()
            .put("type", "object")
            .put("properties", props)
            .put("required", required)
    }

    private fun enumOf(options: JSONArray): JSONArray {
        val out = JSONArray()
        for (i in 0 until options.length()) {
            val value = options.opt(i)?.toString().orEmpty().trim()
            if (value.isNotEmpty()) out.put(value)
        }
        return out
    }

    // ---------------------------------------------------------------- 计划确认（plan_confirm）

    private suspend fun handlePlan(
        ev: JSONObject,
        taskId: String,
        emit: suspend (ChatEvent) -> Unit,
    ): LinrenSse.Redirect? {
        val plan = ev.optJSONObject("plan") ?: JSONObject()
        val title = plan.optString("title").ifBlank { "执行计划" }
        val summary = plan.optString("summary")
        val steps = plan.optJSONArray("steps") ?: plan.optJSONArray("commands") ?: JSONArray()
        val labels = (0 until steps.length()).mapNotNull { steps.opt(it)?.toString()?.trim()?.takeIf { v -> v.isNotEmpty() } }
        if (!ev.optBoolean("needsConfirm", false)) {
            // 只读方案：直接用 Plan 任务卡（data-plan）展示，不再拼 Markdown
            val data = buildJsonObject {
                put("title", title)
                put("description", summary)
                put("streaming", false)
                put(
                    "steps",
                    buildJsonArray {
                        labels.forEach { label ->
                            add(buildJsonObject {
                                put("label", label)
                                put("status", "pending")
                            })
                        }
                    },
                )
            }
            emitTool(emit, ChatEvent.Data("plan-${session.taskId ?: "turn"}-${++session.toolSeq}", "plan", data))
            return null
        }

        val id = "plan-$taskId-${++session.toolSeq}"
        val input = JSONObject().put("title", title).put("summary", summary).put("steps", steps)
        emitTool(emit, ChatEvent.ToolInputStart(id, "plan", title = title))
        emitTool(emit, ChatEvent.ToolInputAvailable(id = id, name = "plan", input = input.toString(), title = title))
        emitTool(emit, ChatEvent.ToolApprovalRequest(id))

        val decision = approver.decide(id)
        val answer: String
        if (decision.approved) {
            emitTool(emit, ChatEvent.ToolApproved(id))
            // 输出推迟到整轮结束：这期间计划卡保持“执行中”，不会被提前标成已完成
            session.pendingPlanToolId = id
            answer = "确认执行，请按计划继续"
        } else {
            emitTool(emit, ChatEvent.ToolDenied(id, decision.reason ?: "已取消计划"))
            answer = "取消计划"
        }
        return LinrenSse.Redirect(
            "/api/ai/answer",
            JSONObject().put("taskId", taskId).put("answer", answer).put("answers", JSONObject()),
        )
    }

    // ---------------------------------------------------------------- 任务进度（progress → data-plan 任务进度卡）

    private suspend fun handleProgress(ev: JSONObject, emit: suspend (ChatEvent) -> Unit) {
        val percent = ev.optInt("percent", 0).coerceIn(0, 100)
        val phase = ev.optString("phase").ifBlank { "task" }
        val label = ev.optString("label").ifBlank { phase }
        val current = ev.optInt("current", -1)
        val total = ev.optInt("total", -1)
        val counter = if (current >= 0 && total > 0) " ($current/$total)" else ""
        session.lastProgressPercent = percent
        session.lastProgressPhase = phase
        session.progressPhases[phase] = "$label$counter · $percent%"
        session.progressFinished = false
        emitProgressCard(emit)
    }

    private suspend fun emitProgressCard(emit: suspend (ChatEvent) -> Unit, finished: Boolean = false) {
        if (session.progressPhases.isEmpty()) return
        session.progressEmitted = true
        session.progressFinished = finished
        val percent = session.lastProgressPercent
        val title = when {
            finished -> "任务进度 · 已结束"
            percent >= 100 -> "任务进度 · 已完成"
            else -> "任务进度 · $percent%"
        }
        // 以最近一次 progress 事件的 phase 为 active：LinkedHashMap 保留首次出现顺序，
        // 多个 phase 交错时 keys.lastOrNull() 会标错正在跑的阶段。
        val active = if (finished || percent >= 100) null else session.lastProgressPhase
        val data = buildJsonObject {
            put("title", title)
            put(
                "description",
                session.progressPhases.values.lastOrNull().orEmpty().substringBeforeLast(" · "),
            )
            put("streaming", !finished && active != null)
            put(
                "steps",
                buildJsonArray {
                    session.progressPhases.forEach { (phase, text) ->
                        add(buildJsonObject {
                            put("label", text)
                            put("status", if (phase == active) "active" else "complete")
                        })
                    }
                },
            )
        }
        emitTool(emit, ChatEvent.Data("progress-${session.taskId ?: "turn"}", "plan", data))
    }

    private suspend fun finishProgress(emit: suspend (ChatEvent) -> Unit) {
        if (!session.progressEmitted || session.progressFinished) return
        // 统一收尾：把还在 active 的阶段标成 complete，避免历史卡片一直转圈
        emitProgressCard(emit, finished = true)
    }

    // ---------------------------------------------------------------- 产物卡（artifact / artifacts → data-artifact）

    private suspend fun handleArtifacts(ev: JSONObject, emit: suspend (ChatEvent) -> Unit) {
        val files = ev.optJSONArray("files") ?: return
        for (i in 0 until files.length()) {
            val file = files.optJSONObject(i) ?: continue
            emitArtifact(
                emit = emit,
                rel = file.optString("rel"),
                dest = file.optString("dest").ifBlank { "work" },
                name = file.optString("name"),
                size = file.optLong("size", 0),
                kind = file.optString("kind").ifBlank { "file" },
            )
        }
    }

    private suspend fun emitArtifact(
        emit: suspend (ChatEvent) -> Unit,
        rel: String,
        dest: String,
        name: String,
        size: Long,
        kind: String,
    ) {
        val cleanRel = rel.trim().trimStart('/')
        if (cleanRel.isEmpty() || cleanRel.contains("..")) return
        val safeDest = dest.takeIf { it == "work" || it == "inbox" || it == "preview" } ?: "work"
        val key = "$safeDest/$cleanRel"
        if (!session.artifactKeys.add(key)) return
        val displayName = name.trim().ifBlank { cleanRel.substringAfterLast('/') }
        val data = buildJsonObject {
            put("rel", cleanRel)
            put("dest", safeDest)
            put("name", displayName)
            put("size", size)
            put("kind", kind)
        }
        emitTool(emit, ChatEvent.Data("artifact-${session.taskId ?: "turn"}-${++session.artifactSeq}", "artifact", data))
    }

    private fun categoryOf(toolName: String): ToolCategory = when {
        toolName == "exec" || toolName.startsWith("terminal") -> ToolCategory.EXECUTE
        toolName.contains("read") || toolName.contains("list") || toolName.contains("inspect") || toolName.contains("status") -> ToolCategory.READ
        toolName.contains("save") || toolName.contains("write") || toolName.contains("edit") || toolName.contains("combine") || toolName.contains("pack") -> ToolCategory.EDIT
        toolName.contains("delete") || toolName.contains("remove") -> ToolCategory.DELETE
        toolName.contains("search") || toolName.contains("github") -> ToolCategory.SEARCH
        toolName.contains("preview") || toolName.contains("fetch") -> ToolCategory.FETCH
        toolName == "plan" || toolName == "plan_confirm" -> ToolCategory.THINK
        else -> ToolCategory.OTHER
    }

    // ---------------------------------------------------------------- 请求体

    private fun chatBody(
        cfg: LinrenConfig,
        taskId: String,
        prompt: String,
        attachments: JSONArray,
        previewFix: Boolean = false,
    ): JSONObject = JSONObject().apply {
        val (model, effort) = LinrenReasoning.effectiveModel(cfg.model, cfg.deepThink)
        put("model", model)
        if (effort != null) put("reasoning_effort", effort)
        put("taskId", taskId)
        put(
            "linren",
            JSONObject().apply {
                put("kind", "main")
                put("task_id", cfg.sessionId)
                put("session_id", cfg.sessionId)
                put("user_input", prompt)
                put("intent_suffix", "")
                put("task_prompt", cfg.taskPrompt)
                put("max_rounds", cfg.maxRounds)
                if (cfg.screenWidthDp > 0 && cfg.screenHeightDp > 0) {
                    put("host_screen", JSONObject().apply {
                        put("widthDp", cfg.screenWidthDp)
                        put("heightDp", cfg.screenHeightDp)
                        put("densityDpi", cfg.densityDpi)
                        put("androidSdk", cfg.androidSdk)
                        put("kind", "android-webview")
                    })
                }
            },
        )
        put("maxInternalSteps", cfg.maxInternalSteps)
        put("maxToolSteps", cfg.maxToolSteps)
        session.execTimeoutProvider?.invoke()?.let { if (it > 0) put("execTimeout", it) }
        put("maxToolResultChars", cfg.maxToolResultChars)
        put("contextBudgetTokens", cfg.contextBudgetTokens)
        put("maxCommandChars", cfg.maxCommandChars)
        put("maxParallelTools", cfg.maxParallelTools)
        put("maxOutputTokens", cfg.maxOutputTokens)
        put("approvalMode", cfg.approvalMode)
        put("execMode", cfg.execMode)
        put("resultCompress", cfg.resultCompress)
        if (previewFix) put("previewFix", true)
        put("maxRounds", cfg.maxRounds)
        put("attachments", attachments)
    }

    private fun lastUserText(history: List<Message>): String {
        val last = history.lastOrNull { it.role == Role.USER } ?: return ""
        return last.parts.filterIsInstance<TextPart>().joinToString("") { it.text }.trim()
    }
}

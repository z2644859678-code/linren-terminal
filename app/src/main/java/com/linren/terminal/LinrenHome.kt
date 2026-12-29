package com.linren.terminal

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.ai.elements.core.chat.ChatController
import dev.ai.elements.core.chat.ChatState
import dev.ai.elements.core.chat.InputResponse
import dev.ai.elements.core.chat.ToolDecision
import dev.ai.elements.core.model.ChatStatus
import dev.ai.elements.core.model.Message
import dev.ai.elements.core.model.Role
import dev.ai.elements.core.model.TextPart
import dev.ai.elements.ui.chat.Conversation
import dev.ai.elements.ui.theme.AiElementStyles
import dev.ai.elements.ui.theme.AiElementsTheme
import dev.ai.elements.ui.theme.ProvideAiElementStyle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

// ---------------------------------------------------------------------------- 配色（与 Linren 主界面一致）

internal val PgBg = Color(0xFF000000)
internal val PgDrawer = Color(0xFF141517)
internal val PgCard = Color(0xFF1C1D1F)
internal val PgCard2 = Color(0xFF202124)
internal val PgCard3 = Color(0xFF2B2C2F)
internal val PgPanel = Color(0xFF1E1F20)
internal val PgBorder = Color(0xFF35373B)
internal val PgLine = Color(0xFF1C1D1F)
internal val PgText = Color(0xFFFFFFFF)
internal val PgDim = Color(0xFFA1A1AA)
internal val PgMute = Color(0xFF71717A)
internal val PgAccent = Color(0xFF2563EB)
internal val PgGreen = Color(0xFF22C55E)
internal val PgBlue = Color(0xFF3B82F6)
internal val PgGray = Color(0xFF6B7280)
internal val PgRed = Color(0xFFFCA5A5)

internal enum class HomeMode { AI, SHELL }

internal data class CmdLine(val kind: String, val text: String)

internal data class WorkspaceFile(val path: String, val isDir: Boolean, val size: Long, val mtime: Long)

/** 预览检测到问题后的确认条：不自动触发 AI，用户点「确认修复」才读报告修复，取消就停。 */
internal data class PreviewFixPrompt(
    val dir: String,
    val verdict: String,
    val key: String,
    val brief: String,
    val detail: String,
)

/** 重启恢复：后端还存在、但本地没有在跑流的未完成 AI 任务。 */
internal data class RecoveredTask(
    val sessionId: String,
    val taskId: String,
    val state: String,
    val step: Int = 0,
    val cmd: String = "",
    val purpose: String = "",
    val toolName: String = "exec",
    val approvalId: String = "",
    val argsHash: String = "",
    val question: String = "",
    val options: List<String> = emptyList(),
    val canResume: Boolean = false,
    val interrupted: Boolean = false,
    val resumeAttempts: Int = 0,
    val errorCode: String = "",
) {
    /** approval：等待高风险命令审批；answer：等待 ask_user 回答；plan：等待计划确认；paused/failed：可断点续跑；running：其他未完成态。 */
    val kind: String
        get() = when {
            state == "WAITING_INPUT" && approvalId.isNotBlank() -> "approval"
            state == "WAITING_ANSWER" -> "answer"
            state == "WAITING_INPUT" -> "plan"
            state == "CANCELLED" -> "paused"
            state == "FAILED" -> "failed"
            else -> "running"
        }
    val needsAnswer: Boolean get() = kind == "answer" || kind == "plan"
}

private fun parseQuestionOptions(q: JSONObject?): List<String> {
    val out = ArrayList<String>()
    q?.optJSONArray("options")?.let { arr ->
        for (i in 0 until arr.length()) {
            val v = arr.opt(i)
            val s = when (v) {
                is JSONObject -> v.optString("label").ifBlank { v.optString("value").ifBlank { v.optString("text") } }
                else -> v?.toString().orEmpty()
            }.trim()
            if (s.isNotEmpty() && s !in out) out.add(s)
        }
    }
    return out
}

private fun parseRecoveredTask(sid: String, taskId: String, task: JSONObject): RecoveredTask {
    val pa = task.optJSONObject("pendingApproval")
    val pq = task.optJSONObject("pendingQuestion")
    return RecoveredTask(
        sessionId = sid,
        taskId = task.optString("taskId").ifBlank { taskId },
        state = task.optString("state").uppercase(),
        step = task.optInt("step", 0),
        cmd = pa?.optString("cmd").orEmpty(),
        purpose = pa?.optString("purpose").orEmpty(),
        toolName = pa?.optString("toolName").orEmpty().ifBlank { "exec" },
        approvalId = pa?.optString("approvalId").orEmpty(),
        argsHash = pa?.optString("argsHash").orEmpty(),
        question = pq?.optString("question").orEmpty(),
        options = parseQuestionOptions(pq),
        canResume = task.optBoolean("canResume", false),
        interrupted = task.optBoolean("interrupted", false),
        resumeAttempts = task.optInt("resumeAttempts", 0),
        errorCode = task.optJSONObject("error")?.optString("code").orEmpty(),
    )
}

private val QUICK_COMMANDS = listOf(
    // proot rootfs：限制 apt 网络等待，避免长连接无输出触发 SSE 断连
    "更新源" to "sudo apt -o Acquire::Retries=1 -o Acquire::http::Timeout=15 -o Acquire::https::Timeout=15 update",
    "已装软件" to "dpkg -l | head -n 15",
    "查看地址" to "ip -brief addr",
    // 最小 Ubuntu rootfs 无 lsb_release / systemd，改用普适命令
    "系统信息" to "uname -a && cat /etc/os-release",
    "服务状态" to "ps aux | grep -E 'linren-agent|python3' | grep -v grep || echo '无匹配进程'",
    "进程诊断" to "ps aux --sort=-%cpu | head -n 6",
    "清空终端" to "clear",
    "后台任务" to "jobs -l",
)

// ---------------------------------------------------------------------------- 状态

internal class LinrenHomeState(host: MainActivity) {
    /** 重新进入应用时换成新的 Activity，任务与对话状态继续沿用同一份。 */
    var host: MainActivity = host
        private set

    companion object {
        @Volatile
        private var shared: LinrenHomeState? = null

        /** 进程内单例：切后台/退出界面不销毁对话状态与进行中的任务；重开应用直接接回。 */
        fun obtain(host: MainActivity): LinrenHomeState {
            val s = shared ?: LinrenHomeState(host).also { shared = it }
            s.attachHost(host)
            return s
        }
    }

    private val store = LinrenStore(host)
    internal val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    // 三期：设置页运维（性能/并发/缓存/清理/插件/MCP/自检）与工作区浏览器状态
    internal val ops = LinrenOpsState(this)
    internal val ws = LinrenWorkspaceState(this)

    var config by mutableStateOf(store.loadConfig())
        private set
    var sessions by mutableStateOf(store.sessions())
        private set
    var activeSid by mutableStateOf(store.activeSessionId)
        private set
    var deepThink by mutableStateOf(store.deepThink(store.activeSessionId))
        private set
    var controller by mutableStateOf(buildController(store.activeSessionId))
        private set

    var mode by mutableStateOf(HomeMode.AI)
    var input by mutableStateOf("")
    var cmdPrefix by mutableStateOf("$")
    var plusOpen by mutableStateOf(false)
    var drawerOpen by mutableStateOf(false)
    var cmdOpen by mutableStateOf(false)
    var sessionsOpen by mutableStateOf(false)
    var settingsOpen by mutableStateOf(false)
    /** 设置页内的详情页 key（timeout/plugins/services/cleanup/perf/conc/cache/auto/heal/about）；null 为设置主页。 */
    var settingsDetail by mutableStateOf<String?>(null)
    var settingsQuery by mutableStateOf("")
    var configOpen by mutableStateOf(false)

    // 写入时长（/api/exec timeout）：与 H5 setTimeoutSetting 等价，落盘到原生 store
    var timeoutSec by mutableStateOf<Int?>(store.execTimeoutSec())
        private set
    var timeoutUnlimited by mutableStateOf(store.execTimeoutUnlimited())
        private set
    var timeoutDefaultSec by mutableStateOf(60)
        private set
    var thinkingText by mutableStateOf<String?>(null)
    var drawerQuery by mutableStateOf("")
    var sessionQuery by mutableStateOf("")
    var editingSid by mutableStateOf<String?>(null)
    var editTitle by mutableStateOf("")
    var cmdLines by mutableStateOf<List<CmdLine>>(emptyList())
        private set
    var cmdRunning by mutableStateOf(false)
        private set
    var statusGuest by mutableStateOf(false)
        private set
    var statusAgent by mutableStateOf(false)
        private set
    var statusHttp by mutableStateOf(false)
        private set
    var statusVersion by mutableStateOf("")
        private set
    var workspaceFiles by mutableStateOf<List<WorkspaceFile>>(emptyList())
        private set
    var fileCount by mutableStateOf(0)
        private set

    /** 全屏 HTML 预览（工作区文件 / 产物卡上的「预览」按钮打开）。 */
    var preview by mutableStateOf<PreviewTarget?>(null)

    /** 已提示过的预览测试报告指纹（目录:更新时间），避免同一份报告反复弹确认。 */
    private var lastPreviewAutoFix = ""

    /** 预览异常待确认：用户点确认才让 AI 读报告并修复；取消即停。 */
    var previewFixPrompt by mutableStateOf<PreviewFixPrompt?>(null)
    /** 下一轮请求是否携带 previewFix 标记（仅用户确认修复时为真，一次性）。 */
    private var nextPreviewFix = false

    // 待发送附件（发送时逐个导入会话工作区，与 H5 附件栏一致）
    var attachments by mutableStateOf<List<PendingAttachment>>(emptyList())
        private set
    var uploading by mutableStateOf(false)
        private set
    var uploadNote by mutableStateOf("")
        private set

    // 未完成任务的恢复点
    var pendingTask by mutableStateOf<RecoveredTask?>(null)
        private set
    var recoverOpen by mutableStateOf(false)
    var recoverAnswer by mutableStateOf("")
    var recoverError by mutableStateOf<String?>(null)
    var recovering by mutableStateOf(false)
        private set
    /** 断点续跑时的实时状态摘要（文本/命令），显示在任务小格里，避免界面像卡死。 */
    var recoverStatus by mutableStateOf("")
        private set

    private var nextTurnAttachments: JSONArray? = null
    private var probeJob: Job? = null
    private var recoverJob: Job? = null
    private var recoverSeq = 0

    init {
        attachHost(host)
    }

    /** 绑定（或重新绑定）Activity：注册文件选择回调，并收起只属于上一位界面的浮层。 */
    private fun attachHost(h: MainActivity) {
        if (h !== host) {
            host = h
            plusOpen = false
            drawerOpen = false
            sessionsOpen = false
            settingsOpen = false
            settingsDetail = null
            configOpen = false
            thinkingText = null
            recoverOpen = false
            preview = null
            ws.open = false
        }
        h.onFilesPicked = { target, files ->
            when (target) {
                "workspace" -> importToWorkspace(files)
                "plugin" -> {
                    val f = files.firstOrNull()
                    if (f == null) toast("未选择插件包") else ops.importPlugin(f.file, f.name)
                }
                else -> addAttachments(files)
            }
        }
    }

    /** Activity 销毁（退出界面/切后台被回收界面）时只解绑回调，不停止正在跑的 AI 任务。 */
    fun detach(h: MainActivity) {
        flushActive()
        if (h === host) h.onFilesPicked = null
    }

    // ------------------------------------------------------------------ 配置

    fun buildCfg(sid: String = activeSid): LinrenConfig {
        val c = config
        return LinrenConfig(
            port = host.currentPort(),
            token = host.localToken(),
            sessionId = sid,
            apiKey = c.apiKey,
            baseUrl = c.baseUrl,
            model = c.model,
            taskPrompt = c.prompt,
            approvalMode = c.approvalMode,
            maxRounds = c.maxRounds,
            maxInternalSteps = c.maxInternalSteps,
            maxToolSteps = c.maxToolSteps,
            maxToolResultChars = c.maxToolResultChars,
            contextBudgetTokens = c.contextBudgetTokens,
            maxCommandChars = c.maxCommandChars,
            maxParallelTools = c.maxParallelTools,
            maxOutputTokens = c.maxOutputTokens,
            execMode = c.execMode,
            resultCompress = c.resultCompress,
            deepThink = deepThink,
            screenWidthDp = host.resources.configuration.screenWidthDp,
            screenHeightDp = host.resources.configuration.screenHeightDp,
            densityDpi = host.resources.displayMetrics.densityDpi,
            androidSdk = android.os.Build.VERSION.SDK_INT,
        )
    }

    fun applyConfig(baseUrl: String, apiKey: String, model: String, models: List<String>, prompt: String) {
        val c = config.copy(
            baseUrl = baseUrl.trim().ifBlank { LinrenAiConfig.DEFAULT_BASE },
            apiKey = apiKey.trim(),
            model = model.trim(),
            models = models,
            prompt = prompt,
        )
        store.saveConfig(c)
        config = c
        if (!reasoningSupported()) changeDeepThink(false)
    }

    fun updateLimits(
        approvalMode: String = config.approvalMode,
        maxRounds: Int = config.maxRounds,
        maxToolSteps: Int = config.maxToolSteps,
        maxInternalSteps: Int = config.maxInternalSteps,
        maxToolResultChars: Int = config.maxToolResultChars,
        contextBudgetTokens: Int = config.contextBudgetTokens,
        execMode: String = config.execMode,
        resultCompress: String = config.resultCompress,
        maxCommandChars: Int = config.maxCommandChars,
        maxParallelTools: Int = config.maxParallelTools,
        maxOutputTokens: Int = config.maxOutputTokens,
    ) {
        val c = config.copy(
            approvalMode = approvalMode,
            maxRounds = maxRounds.coerceIn(4, 1000),
            maxToolSteps = maxToolSteps.coerceIn(10, 2000),
            maxInternalSteps = maxInternalSteps.coerceIn(5, 200),
            maxToolResultChars = maxToolResultChars.coerceIn(500, 30000),
            contextBudgetTokens = contextBudgetTokens.coerceIn(8000, 128000),
            maxCommandChars = maxCommandChars.coerceIn(8000, 32000),
            maxParallelTools = maxParallelTools.coerceIn(1, 16),
            maxOutputTokens = maxOutputTokens.coerceIn(512, 16384),
            execMode = if (execMode == "batch" || execMode == "script") execMode else "single",
            resultCompress = if (resultCompress == "max" || resultCompress == "off") resultCompress else "smart",
        )
        store.saveConfig(c)
        config = c
        // 热调整：当前会话有正在跑/未收尾的任务时，立即把新上限/预算写给后端任务（下一轮生效）
        val tid = store.pendingTaskId(activeSid)
        if (tid != null) {
            scope.launch {
                val r = runCatching {
                    LinrenHttp.postJson(
                        buildCfg(), "/api/ai/task/$tid/tune",
                        JSONObject().apply {
                            put("taskId", tid)
                            put("maxRounds", c.maxRounds)
                            put("maxToolSteps", c.maxToolSteps)
                            put("maxInternalSteps", c.maxInternalSteps)
                            put("maxToolResultChars", c.maxToolResultChars)
                            put("contextBudgetTokens", c.contextBudgetTokens)
                            put("maxCommandChars", c.maxCommandChars)
                            put("maxParallelTools", c.maxParallelTools)
                            put("maxOutputTokens", c.maxOutputTokens)
                            put("execMode", c.execMode)
                            put("resultCompress", c.resultCompress)
                            put("approvalMode", c.approvalMode)
                        }, 10_000,
                    )
                }.getOrNull()
                if (r?.optBoolean("ok") == true) {
                    toast(if (r.optBoolean("live")) "已热更新当前任务的上限 / 预算"
                    else "已写入该任务；现在点「继续」即按新上限生效")
                }
            }
        }
    }

    fun reasoningSupported(): Boolean = LinrenReasoning.supported(config.model)

    fun reasoningHint(): String = LinrenReasoning.hint(config.model, deepThink)

    fun changeDeepThink(on: Boolean) {
        val next = on && reasoningSupported()
        store.setDeepThink(activeSid, next)
        deepThink = next
    }

    fun toggleMode() {
        mode = if (mode == HomeMode.AI) HomeMode.SHELL else HomeMode.AI
        // 指令模式与 >_ 命令面板联动：进入指令模式直接展开命令输出，回到 AI 模式收起
        cmdOpen = mode == HomeMode.SHELL
        toast(if (mode == HomeMode.AI) "已切换至 AI模式" else "已切换至 指令模式")
    }

    // ------------------------------------------------------------------ 会话

    private fun buildController(sid: String): ChatController {
        val stored = store.messages(sid).mapIndexed { idx, m ->
            Message(
                id = "h-$sid-$idx-${m.time}",
                role = if (m.role == "user") Role.USER else Role.ASSISTANT,
                parts = listOf(TextPart(id = "h-$sid-$idx-t", text = m.text)),
                createdAt = m.time,
            )
        }
        return ChatController(
            backend = { approver ->
                val sess = LinrenSession(buildCfg(sid))
                // 单条命令超时跟随设置页（默认/自定义秒数/不限制），不再固定 60 秒把长编译掐掉
                sess.execTimeoutProvider = { effectiveExecTimeoutSec() }
                // AI 在后台执行的命令/工具实时镜像到只读命令框（回调在 IO 线程，切回主线程再改状态）
                sess.onCmdLog = { kind, text ->
                    if (sid == activeSid) {
                        scope.launch { appendCmd(kind, text) }
                    }
                }
                // 后端生成/合并好预览（含 AI 调 workspace.combine）后自动打开预览页，直接可测
                sess.onPreview = { dir, file, title, missing ->
                    if (sid == activeSid) {
                        scope.launch {
                            val cfg = buildCfg(sid)
                            val warns = ArrayList<String>()
                            if (missing.isNotEmpty()) {
                                val names = missing.take(6).joinToString("、")
                                val more = if (missing.size > 6) " 等 ${missing.size} 项" else ""
                                warns.add("缺少页面资源：$names$more（页面可能空白或样式丢失）")
                            }
                            preview = PreviewTarget(
                                dir = dir,
                                file = file,
                                title = title.ifBlank { file },
                                url = previewUrlOf(cfg, dir, file),
                                cfg = cfg,
                                warnings = warns,
                            )
                        }
                    }
                }
                sess.pendingAttachments = nextTurnAttachments
                nextTurnAttachments = null
                sess.pendingPreviewFix = nextPreviewFix
                nextPreviewFix = false
                sess.onTaskId = { tid ->
                    if (tid == null) {
                        store.clearPendingTaskId(sid)
                        if (sid == activeSid && pendingTask != null) {
                            pendingTask = null
                            recoverOpen = false
                        }
                    } else {
                        store.setPendingTaskId(sid, tid)
                        if (sid == activeSid && pendingTask?.taskId != tid) {
                            pendingTask = null
                            recoverOpen = false
                        }
                    }
                }
                sess.onTaskSettled = { _ ->
                    // 暂停/失败收尾后保留的断点：刷新恢复条，界面出现「继续」可直接续跑
                    if (sid == activeSid) {
                        scope.launch {
                            delay(500)
                            probePendingTask()
                        }
                    }
                }
                LinrenChatBackend(sess, approver)
            },
            scope = scope,
            initialMessages = stored,
        )
    }

    /** 把当前控制器里的文本消息落盘；顺带按首条用户消息自动起标题。 */
    fun flushActive() {
        val st = controller.state.value
        val saved = ArrayList<LinrenStoredMessage>()
        st.messages.forEach { m ->
            val text = m.text.trim()
            if (text.isEmpty()) return@forEach
            saved.add(
                LinrenStoredMessage(
                    role = if (m.role == Role.USER) "user" else "assistant",
                    text = text,
                    time = if (m.createdAt > 0) m.createdAt else System.currentTimeMillis(),
                )
            )
        }
        store.saveMessages(activeSid, saved)

        val idx = sessions.indexOfFirst { it.id == activeSid }
        if (idx < 0) return
        val cur = sessions[idx]
        val firstUser = saved.firstOrNull { it.role == "user" }?.text
        val newTitle = if (cur.title == "新会话" || cur.title.isBlank()) {
            firstUser?.replace('\n', ' ')?.trim()?.take(20)?.ifBlank { "新会话" } ?: cur.title
        } else {
            cur.title
        }
        if (newTitle != cur.title || System.currentTimeMillis() - cur.updatedAt > 1000) {
            val list = sessions.toMutableList()
            list[idx] = cur.copy(title = newTitle, updatedAt = System.currentTimeMillis())
            sessions = list
            store.saveSessions(list)
        }
    }

    /** 停止当前回复并主动断开正在读取的 SSE，避免旧连接一直阻塞到读超时。 */
    private fun stopCurrentTurn() {
        runCatching { controller.stop() }
        LinrenSse.abortActive()
    }

    fun switchSession(sid: String) {
        drawerOpen = false
        sessionsOpen = false
        editingSid = null
        if (sid == activeSid) return
        flushActive()
        stopCurrentTurn()
        recoverSeq++
        recoverJob?.cancel()
        recoverJob = null
        recovering = false
        recoverStatus = ""
        activeSid = sid
        store.setActiveSessionId(sid)
        deepThink = store.deepThink(sid)
        pendingTask = null
        recoverOpen = false
        recoverError = null
        nextTurnAttachments = null
        preview = null
        controller = buildController(sid)
        probePendingTask()
        refreshWorkspace()
    }

    private fun resetTo(sid: String) {
        stopCurrentTurn()
        recoverSeq++
        recoverJob?.cancel()
        recoverJob = null
        recovering = false
        recoverStatus = ""
        activeSid = sid
        store.setActiveSessionId(sid)
        deepThink = store.deepThink(sid)
        pendingTask = null
        recoverOpen = false
        recoverError = null
        nextTurnAttachments = null
        preview = null
        controller = buildController(sid)
        probePendingTask()
        refreshWorkspace()
    }

    fun newSession() {
        flushActive()
        val s = store.createSession()
        sessions = store.sessions()
        resetTo(s.id)
        // 新窗口即建专属工作区目录（各会话独立，互不可见）
        initSessionWorkspace(s.id)
        plusOpen = false
        drawerOpen = false
        sessionsOpen = false
        cmdOpen = false
        ws.open = false
    }

    /** 让后端为新会话创建专属工作区文件夹（每个窗口独立隔离）。 */
    private fun initSessionWorkspace(sid: String) {
        scope.launch {
            runCatching {
                LinrenHttp.postJson(buildCfg(sid), "/api/workspace/session-init", JSONObject(), 10_000)
            }
            if (sid == activeSid) refreshWorkspace()
        }
    }

    fun deleteSession(sid: String) {
        val wasActive = sid == activeSid
        val pendingTid = store.pendingTaskId(sid)
        store.deleteSession(sid)
        sessions = store.sessions()
        if (wasActive) resetTo(store.activeSessionId)
        if (editingSid == sid) editingSid = null
        // 关闭属于该会话的预览并清掉 WebView 的 IndexedDB/localStorage/缓存
        if (preview?.cfg?.sessionId == sid) preview = null
        clearPreviewWebData(host)
        // 同步删除后端分区（工作区文件/历史/预览/记忆/删除日志/任务/对话快照），避免残留与跨区泄露
        val cfg = buildCfg(sid)
        scope.launch {
            runCatching {
                if (pendingTid != null) {
                    LinrenHttp.postJson(cfg, "/api/ai/task/$pendingTid/cancel",
                        JSONObject().put("taskId", pendingTid), 8000)
                }
            }
            val res = runCatching {
                LinrenHttp.postJson(cfg, "/api/workspace/session-purge",
                    JSONObject().put("sessionId", sid), 15_000)
            }.getOrNull()
            val ok = res?.optBoolean("ok", false) == true
            toast(if (ok) "已删除会话及其独立工作区数据" else "会话已删除（工作区清理可能在后台继续）")
        }
    }

    fun renameSession(sid: String, title: String) {
        val clean = title.trim().take(40)
        if (clean.isEmpty()) return
        val list = sessions.map { if (it.id == sid) it.copy(title = clean) else it }
        sessions = list
        store.saveSessions(list)
        editingSid = null
    }

    fun togglePin(sid: String) {
        val list = sessions.map { if (it.id == sid) it.copy(pinned = !it.pinned) else it }
        sessions = list
        store.saveSessions(list)
        editingSid = null
    }

    fun sortedSessions(query: String): List<LinrenChatSession> {
        val q = query.trim().lowercase()
        return sessions
            .filter { q.isEmpty() || it.title.lowercase().contains(q) || it.id.lowercase().contains(q) }
            .sortedWith(compareByDescending<LinrenChatSession> { it.pinned }.thenByDescending { it.updatedAt })
    }

    // ------------------------------------------------------------------ 发送 / 附件 / 回答 / 审批

    fun send(raw: String): Boolean {
        val text = raw.trim()
        val atts = attachments
        if (text.isEmpty() && atts.isEmpty()) return false
        if (uploading) {
            toast("附件正在上传，请稍候")
            return false
        }
        if (mode == HomeMode.SHELL) {
            if (atts.isEmpty()) {
                execCommand(text)
                return true
            }
            // 指令模式：附件先导入工作区再执行命令；没有命令时只导入
            uploadAttachments(atts) { uploaded ->
                if (text.isNotEmpty()) execCommand(text)
                else if (uploaded.isNotEmpty()) toast("附件已导入工作区")
            }
            return true
        }
        // 断点续跑进行中：不允许再起新任务，避免两个任务抢同一会话
        if (recovering) {
            toast("正在从断点继续任务，请稍候或先点上方「停止」")
            return false
        }
        // AI 模式：正在跑（且不是等待回答/审批）时拒绝，保留输入与附件
        val st = controller.state.value
        val waitingInput = st.inputRequests.isNotEmpty()
        val waitingApproval = lastPendingApproval(st.messages) != null
        if (st.isBusy && !waitingInput && !waitingApproval) {
            toast("AI 正在工作中，请等待或先点上方「停止」终止当前任务")
            return false
        }
        if (atts.isEmpty()) {
            sendAi(text, emptyList())
            return true
        }
        uploadAttachments(atts) { uploaded ->
            if (uploaded.isEmpty()) {
                toast("附件导入失败，未发送")
            } else {
                sendAi(text, uploaded)
            }
        }
        return true
    }

    private fun sendAi(text: String, uploaded: List<UploadedAttachment>) {
        val st = controller.state.value
        val pendingInput = st.inputRequests.lastOrNull()
        val pendingApproval = lastPendingApproval(st.messages)
        when {
            pendingInput != null -> {
                val reply = if (text.isEmpty()) uploaded.joinToString("、") { it.name } else text
                controller.respondToInput(
                    pendingInput.id,
                    InputResponse.Accept(buildJsonObject { put("__free", reply) }),
                )
            }
            pendingApproval != null -> {
                // 等待审批时的输入表示“不要执行这一步，改按我说的来”：
                // 直接把文字作为拒绝原因交给后端，由模型在当前任务里接着处理，
                // 不再把同一句话排进队列（否则任务结束后会重复再发一遍）。
                val names = uploaded.joinToString("、") { it.name }
                val reply = when {
                    text.isNotEmpty() && names.isNotEmpty() -> "$text（附件：$names）"
                    text.isNotEmpty() -> text
                    else -> names
                }
                controller.respondToApproval(pendingApproval.id, ToolDecision(false, reason = reply))
            }
            else -> {
                nextTurnAttachments = toAttachmentsJson(uploaded)
                maybeAutoPreview(uploaded)
                // 同一会话里存在暂停/失败的未完成任务：直接发消息视为「从断点继续」并带上新要求，
                // 不新建任务、不把它已完成的步骤重跑一遍（想彻底开新任务请新建窗口——窗口工作区独立）
                val pt = pendingTask
                if (pt != null && (pt.kind == "paused" || pt.kind == "failed") && pt.sessionId == activeSid
                    && !st.isBusy && !recovering) {
                    val msg = composeMessageText(text, uploaded)
                    nextTurnAttachments = null
                    appendUserMessage(msg)
                    toast("从上次断点继续任务")
                    runRecoverStream(pt, "/api/ai/task/${pt.taskId}/resume", withLimits(JSONObject().apply {
                        put("taskId", pt.taskId)
                        put("message", msg)
                    }))
                    flushActive()
                    return
                }
                controller.send(composeMessageText(text, uploaded))
            }
        }
        flushActive()
    }

    private fun composeMessageText(text: String, uploaded: List<UploadedAttachment>): String {
        if (uploaded.isEmpty()) return text
        val files = "📎 " + uploaded.joinToString("、") { it.name }
        return if (text.isBlank()) files else "$text\n$files"
    }

    private fun toAttachmentsJson(uploaded: List<UploadedAttachment>): JSONArray = JSONArray().apply {
        uploaded.forEach { u ->
            put(JSONObject().apply {
                put("name", u.name)
                put("rel", u.rel)
                put("dest", u.dest)
                put("size", u.size)
            })
        }
    }

    /** 把待发送附件逐个导入到会话 work 工作区；成功的移出附件栏，失败的留在栏里可重试。 */
    private fun uploadAttachments(atts: List<PendingAttachment>, onDone: (List<UploadedAttachment>) -> Unit) {
        if (uploading || atts.isEmpty()) return
        uploading = true
        val sidAtStart = activeSid
        scope.launch {
            val uploaded = ArrayList<UploadedAttachment>()
            val failed = ArrayList<PendingAttachment>()
            val cfg = buildCfg()
            atts.forEachIndexed { idx, a ->
                uploadNote = "正在导入 ${idx + 1}/${atts.size}：${a.name}"
                val res = LinrenUpload.importFile(cfg, a.file, a.name, "work")
                val item = res.getOrNull()
                if (item != null) {
                    uploaded.add(item)
                    runCatching { a.file.delete() }
                } else {
                    failed.add(a)
                    toast("导入失败：${a.name} · ${res.exceptionOrNull()?.message ?: "未知错误"}")
                }
            }
            uploading = false
            uploadNote = ""
            val touched = atts.map { it.id }.toSet()
            val failedIds = failed.map { it.id }.toSet()
            attachments = attachments.filter { it.id !in touched || it.id in failedIds }
            if (uploaded.isNotEmpty()) {
                toast("已导入到工作区：" + uploaded.joinToString("、") { it.name })
                refreshWorkspace()
            }
            if (activeSid != sidAtStart) {
                toast("会话已切换，本次未发送")
                return@launch
            }
            onDone(uploaded)
        }
    }

    /** 工作区归属待确认请求：kind=import 导入选中的文件；kind=move 把 path 移到目标会话。 */
    var wsPick by mutableStateOf<WsPick?>(null)

    /** + 菜单「导入到工作区」/ 工作区页「导入文件」：先选目标工作区（默认当前会话），一点即导入。 */
    fun importToWorkspace(files: List<PendingAttachment>) {
        if (files.isEmpty()) {
            toast("未选择文件")
            return
        }
        if (uploading) {
            toast("正在上传，请稍候")
            files.forEach { runCatching { it.file.delete() } }
            return
        }
        wsPick = WsPick("import", files = files)
    }

    /** 取消目标工作区选择：导入请求要把已复制的临时附件清掉，避免缓存越积越多。 */
    fun cancelWsPick() {
        val p = wsPick ?: return
        if (p.kind == "import") p.files.forEach { runCatching { it.file.delete() } }
        wsPick = null
    }

    /** 工作区文件「归属会话」：改文件/文件夹归属到指定会话工作区（可选子文件夹）。 */
    fun askMoveToWorkspace(path: String) {
        if (path.isBlank()) return
        wsPick = WsPick("move", path = path, paths = listOf(path))
    }

    fun askMoveToWorkspaceMany(paths: List<String>) {
        val clean = paths.filter { it.isNotBlank() }
        if (clean.isEmpty()) {
            toast("请先勾选要移动的文件")
            return
        }
        wsPick = WsPick("move", path = clean.first(), paths = clean)
    }

    fun commitWsPick(pick: WsPick, targetSid: String, subdir: String = "") {
        val sid = targetSid.trim().ifBlank { activeSid }
        val sub = subdir.trim().trim('/')
        when (pick.kind) {
            "move" -> startMoveToWorkspace(pick.paths.ifEmpty { listOf(pick.path) }, sid, sub)
            else -> startImportToWorkspace(pick.files, sid, sub)
        }
    }

    internal fun workspaceTitle(sid: String): String =
        sessions.firstOrNull { it.id == sid }?.title?.takeIf { it.isNotBlank() } ?: sid

    private fun startImportToWorkspace(files: List<PendingAttachment>, targetSid: String, subdir: String = "") {
        if (uploading) {
            toast("正在上传，请稍候")
            files.forEach { runCatching { it.file.delete() } }
            return
        }
        uploading = true
        scope.launch {
            val okList = ArrayList<UploadedAttachment>()
            val cfg = buildCfg()
            files.forEachIndexed { idx, a ->
                uploadNote = "正在导入 ${idx + 1}/${files.size}：${a.name}"
                val res = LinrenUpload.importFile(cfg, a.file, a.name, "work", targetSid, subdir)
                val item = res.getOrNull()
                if (item != null) {
                    okList.add(item)
                    runCatching { a.file.delete() }
                } else {
                    toast("导入失败：${a.name} · ${res.exceptionOrNull()?.message ?: "未知错误"}")
                }
            }
            uploading = false
            uploadNote = ""
            if (okList.isNotEmpty()) {
                val names = okList.joinToString("、") { it.name }
                val where = "「${workspaceTitle(targetSid)}」" + if (subdir.isNotBlank()) "/${subdir.trim('/')}" else ""
                if (targetSid == activeSid) {
                    toast("已导入到会话文件夹$where：$names")
                    maybeAutoPreview(okList)
                } else {
                    toast("已导入到会话文件夹$where：$names")
                }
                refreshWorkspace()
            }
        }
    }

    private fun startMoveToWorkspace(paths: List<String>, targetSid: String, subdir: String = "") {
        val list = paths.filter { it.isNotBlank() }
        if (list.isEmpty()) return
        if (targetSid == activeSid && subdir.isBlank()) {
            toast("已经在当前会话文件夹")
            return
        }
        scope.launch {
            var okCount = 0
            var renamedNote = ""
            var firstErr = ""
            for (path in list) {
                val r = runCatching {
                    LinrenHttp.postJson(buildCfg(), "/api/workspace/move", JSONObject().apply {
                        put("rel", path)
                        put("from", "work")
                        put("sessionId", targetSid)
                        put("to", "work")
                        if (subdir.isNotBlank()) put("toSub", subdir)
                    })
                }.getOrNull()
                if (r != null && r.optBoolean("ok")) {
                    okCount++
                    val renamed = r.optString("renamed")
                    if (renamed.isNotBlank() && renamedNote.isEmpty()) renamedNote = renamed
                    if (ws.file?.path == path) ws.file = null
                } else if (firstErr.isEmpty()) {
                    firstErr = r?.optString("error")?.takeIf { it.isNotBlank() } ?: "网络错误"
                }
            }
            val where = "「${workspaceTitle(targetSid)}」" + if (subdir.isNotBlank()) "/${subdir.trim('/')}" else ""
            if (okCount > 0) {
                toast("已移动到会话文件夹$where $okCount 项" +
                    if (renamedNote.isNotBlank()) "（同名改名为 $renamedNote）" else "")
                if (ws.selected.isNotEmpty()) ws.selected = emptySet()
                refreshWorkspace()
            } else {
                toast("移动失败：" + firstErr)
            }
        }
    }

    fun addAttachments(files: List<PendingAttachment>) {
        if (files.isEmpty()) return
        val list = attachments.toMutableList()
        var added = 0
        for (f in files) {
            if (f.size <= 0L) {
                toast("空文件不可附加：${f.name}")
                runCatching { f.file.delete() }
                continue
            }
            if (f.size > LinrenUpload.MAX_BYTES) {
                toast("文件超过 50MB 上限：${f.name}")
                runCatching { f.file.delete() }
                continue
            }
            if (list.any { it.name == f.name && it.size == f.size }) {
                runCatching { f.file.delete() }
                continue
            }
            if (list.size >= LinrenUpload.MAX_ATTACHMENTS) {
                toast("最多附加 ${LinrenUpload.MAX_ATTACHMENTS} 个文件")
                runCatching { f.file.delete() }
                break
            }
            list.add(f)
            added++
        }
        attachments = list
        if (added > 0) toast(if (added > 1) "已选 $added 个文件，输入要求后一起发送" else "已选文件，输入要求后一起发送")
    }

    fun removeAttachment(id: String) {
        val item = attachments.firstOrNull { it.id == id }
        attachments = attachments.filterNot { it.id == id }
        item?.let { runCatching { it.file.delete() } }
    }

    fun clearCmd() {
        cmdLines = emptyList()
    }

    fun stop() {
        stopCurrentTurn()
        flushActive()
        // 暂停后拉一次任务状态：后端保留断点，界面出现「继续」可从断点续跑
        scope.launch {
            delay(1200)
            probePendingTask()
            delay(1400)
            probePendingTask()
        }
    }

    fun thinkingSnapshot(): String {
        val m = controller.state.value.messages.lastOrNull { it.role == Role.ASSISTANT }
        return m?.text?.trim().orEmpty()
    }

    // ------------------------------------------------------------------ 指令模式（/api/exec）

    fun execCommand(raw: String) {
        val cmd = raw.trim()
        if (cmd.isEmpty() || cmdRunning) return
        if (cmd == "clear") {
            cmdLines = emptyList()
            return
        }
        cmdLines = (cmdLines + CmdLine("cmd", "$cmdPrefix $cmd")).takeLast(800)
        cmdRunning = true
        scope.launch {
            var done = false
            try {
                LinrenSse.stream(buildCfg(), "/api/exec", JSONObject().apply {
                    put("commands", JSONArray().put(cmd))
                    put("confirm", false)
                    put("sessionId", activeSid)
                    put("prefix", cmdPrefix)
                    // 写入时长：无限制走上限 86400s；自定义值钳制 5..86400；未设置则不传、走后端默认
                    val eff = effectiveExecTimeoutSec()
                    if (eff > 0) put("timeout", eff)
                }) { ev ->
                    when {
                        ev.has("data") && !ev.has("ok") -> {
                            val kind = if (ev.optString("stream") == "stderr") "err" else "out"
                            appendCmd(kind, ev.optString("data"))
                        }
                        ev.has("exitCode") || ev.has("ok") || ev.has("errorClass") -> {
                            val code = if (ev.has("exitCode")) ev.opt("exitCode").toString() else "?"
                            val cls = ev.optString("errorClass")
                                .ifBlank { if (ev.optBoolean("ok")) "success" else "command_failed" }
                            appendCmd("dim", "# 退出码 $code · $cls")
                            done = true
                        }
                    }
                    true
                }
                if (!done) appendCmd("err", "[流已结束，未收到结束事件]")
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                appendCmd("err", "[错误] " + (e.message ?: "执行失败"))
            } finally {
                cmdRunning = false
            }
        }
    }

    private fun appendCmd(kind: String, text: String) {
        if (text.isEmpty()) return
        val lines = text.trimEnd('\n').split('\n').map { CmdLine(kind, it) }
        cmdLines = (cmdLines + lines).takeLast(800)
    }

    // ------------------------------------------------------------------ 状态 / 工作区

    fun refreshStatus() {
        scope.launch {
            val res = runCatching { LinrenHttp.getJson(buildCfg(), "/api/status") }
            val o = res.getOrNull()
            val httpOk = res.isSuccess && o != null
            val ok = httpOk && o!!.optBoolean("ok", false)
            // http ok：本机 agent 的 HTTP 能应答；guest connected：guest 侧返回了 status；
            // agent connected：协议栈（LinRenHuskBridge）在线。三项分开判定，不再一荣俱荣。
            statusHttp = httpOk
            statusGuest = ok && (o!!.optString("backend").isBlank() || o!!.optString("backend") == "husk-guest")
            statusAgent = ok && o!!.optJSONObject("protocol")?.optString("server")?.isNotBlank() == true
            if (ok) statusVersion = o!!.optString("version")
            o?.optJSONObject("timeoutPolicy")?.optInt("default", 0)?.let { d ->
                if (d > 0) timeoutDefaultSec = d
            }
        }
    }

    /** 实际传给 /api/exec 的 timeout 秒数；0 表示不传（走后端默认）。 */
    internal fun effectiveExecTimeoutSec(): Int = when {
        timeoutUnlimited -> 86400
        timeoutSec != null -> timeoutSec!!.coerceIn(5, 86400)
        else -> 0
    }

    /** 设置写入时长（秒；null=走后端默认）与无限制开关；持久化到原生 store。 */
    fun setExecTimeout(sec: Int?, unlimited: Boolean) {
        val clean = if (unlimited) timeoutSec else sec?.coerceIn(5, 86400)
        timeoutUnlimited = unlimited
        timeoutSec = clean
        store.setExecTimeout(clean, unlimited)
    }

    /** 打开设置页（可选直接进详情）。 */
    fun openSettings(detail: String? = null) {
        plusOpen = false
        drawerOpen = false
        sessionsOpen = false
        settingsQuery = ""
        settingsDetail = detail
        settingsOpen = true
        if (detail == null) ops.refreshCheckpointStatus()
    }

    /** 设置页 → AI 与模型配置；关闭配置页后回到设置主页（由 HomeScreen 叠放顺序保证）。 */
    fun openConfig() {
        settingsDetail = null
        settingsOpen = true
        configOpen = true
    }

    /** 设置页 → 文件工作区（全屏浏览器，返回时回到设置页）。 */
    fun openWorkspaceFromSettings() {
        settingsDetail = null
        ws.open(true)
    }

    /** 工作区浏览器（从设置进入）返回设置页。 */
    fun reopenSettings() {
        settingsDetail = null
        settingsOpen = true
    }

    /** 工作区测试运行前：关闭所有浮层/页面回到主屏并展开命令输出。 */
    fun goHomeForExec() {
        settingsOpen = false
        settingsDetail = null
        configOpen = false
        ws.open = false
        plusOpen = false
        drawerOpen = false
        sessionsOpen = false
        recoverOpen = false
    }

    // ------------------------------------------------------------------ 未完成任务恢复

    /** 查询当前会话保存的未完成任务；终态自动清掉，非终态进入恢复条。 */
    fun probePendingTask() {
        val sid = activeSid
        val tid = store.pendingTaskId(sid)
        if (tid == null) {
            if (pendingTask != null) {
                pendingTask = null
                recoverOpen = false
            }
            return
        }
        // 续跑/流式进行中不由轮询改写状态条；手动刷新也能重新发起（旧查询直接作废）
        if (recovering) return
        probeJob?.cancel()
        probeJob = scope.launch {
            val json = withTimeoutOrNull(8000) {
                runCatching { LinrenHttp.getJson(buildCfg(sid), "/api/ai/task/$tid") }.getOrNull()
            }
            // 网络超时/失败：保留当前恢复点，不能误判成任务不存在
            if (json == null) return@launch
            if (sid != activeSid || recovering) return@launch
            val task = json.takeIf { it.optBoolean("ok") }?.optJSONObject("task")
            if (task == null) {
                store.clearPendingTaskId(sid)
                if (sid == activeSid && !recovering) {
                    pendingTask = null
                    recoverOpen = false
                }
                return@launch
            }
            val live = json.optBoolean("live", false)
            if (task.optString("state").uppercase() == "RUNNING" && !live) {
                // 执行线程已不在（进程重启/被杀）：按可续跑的中断处理，保留断点，不判死
                task.put("state", "CANCELLED")
                task.put("interrupted", true)
                task.put("canResume", true)
            }
            val st2 = task.optString("state").uppercase()
            val resumable = task.optBoolean("canResume", false)
            if (st2 == "DONE" || ((st2 == "CANCELLED" || st2 == "FAILED") && !resumable)) {
                store.clearPendingTaskId(sid)
                if (sid == activeSid) {
                    pendingTask = null
                    recoverOpen = false
                }
                return@launch
            }
            if (sid == activeSid && !recovering) {
                val rec = parseRecoveredTask(sid, tid, task)
                pendingTask = rec
                maybeAutoResume(rec)
            }
        }
    }

    fun openRecover() {
        recoverError = null
        recoverAnswer = ""
        recoverOpen = true
    }

    /** 挂回仍在后台运行的任务：从当前事件位置续读，实时显示输出；不重复回放旧事件。 */
    fun recoverAttach() {
        val t = pendingTask ?: return
        if (recovering) return
        recoverOpen = false
        runRecoverStream(t, "/api/ai/task/${t.taskId}/stream", JSONObject().apply {
            put("taskId", t.taskId)
            put("since", 1_000_000_000)
        })
    }

    fun recoverCancel() {
        val t = pendingTask ?: return
        // 取消永远可用：先断开前端正在等待的续跑流并复位状态，再通知后端停止
        recoverSeq++
        runCatching { LinrenSse.abortActive() }
        recoverJob?.cancel()
        recoverJob = null
        recovering = false
        recoverStatus = ""
        store.clearPendingTaskId(t.sessionId)
        if (t.sessionId == activeSid) {
            pendingTask = null
            recoverOpen = false
        }
        toast("已取消未完成的任务")
        scope.launch {
            runCatching {
                LinrenHttp.postJson(
                    buildCfg(t.sessionId),
                    "/api/ai/task/${t.taskId}/cancel",
                    JSONObject().put("taskId", t.taskId),
                    10_000,
                )
            }
        }
    }

    /** 应用被系统杀掉后重进：自动从持久化断点续跑一次（最多 2 次，避免崩溃循环）。 */
    private fun maybeAutoResume(t: RecoveredTask) {
        if (!t.interrupted || t.resumeAttempts >= 2) return
        if (t.state != "CANCELLED" && t.state != "FAILED") return
        if (!t.canResume || t.approvalId.isNotBlank()) return
        if (recovering) return
        if (t.sessionId != activeSid) return
        if (controller.state.value.isBusy) return
        toast("检测到上次任务被系统中断，正在从断点继续")
        runRecoverStream(t, "/api/ai/task/${t.taskId}/resume",
            withLimits(JSONObject().put("taskId", t.taskId)))
    }

    /** 「继续」请求体：带上当前设置页刚调整过的上限/预算/模式，点继续立刻按新设置生效。 */
    private fun withLimits(body: JSONObject): JSONObject {
        val c = config
        body.put("maxRounds", c.maxRounds)
        body.put("maxToolSteps", c.maxToolSteps)
        body.put("maxInternalSteps", c.maxInternalSteps)
        body.put("execTimeout", effectiveExecTimeoutSec())
        body.put("maxToolResultChars", c.maxToolResultChars)
        body.put("contextBudgetTokens", c.contextBudgetTokens)
        body.put("maxCommandChars", c.maxCommandChars)
        body.put("maxParallelTools", c.maxParallelTools)
        body.put("maxOutputTokens", c.maxOutputTokens)
        body.put("execMode", c.execMode)
        body.put("resultCompress", c.resultCompress)
        body.put("approvalMode", c.approvalMode)
        return body
    }

    /** 从暂停/失败的断点继续任务：后端沿用已完成的工具消息，只续跑剩余步骤。 */
    fun recoverResume() {
        val t = pendingTask ?: return
        if (recovering) return
        runRecoverStream(t, "/api/ai/task/${t.taskId}/resume",
            withLimits(JSONObject().put("taskId", t.taskId)))
    }

    fun recoverApprove(approved: Boolean, edited: String? = null) {
        val t = pendingTask ?: return
        if (recovering) return
        val body = JSONObject().apply {
            put("taskId", t.taskId)
            put("approvalId", t.approvalId)
            put("argsHash", t.argsHash)
        }
        val edit = edited?.trim().orEmpty()
        if (approved && edit.isNotEmpty() && edit != t.cmd) {
            body.put("decision", "edit")
            body.put("cmd", edit)
        } else {
            body.put("decision", if (approved) "allow" else "reject")
        }
        runRecoverStream(t, "/api/ai/approve", body)
    }

    fun recoverSubmitAnswer(raw: String) {
        val t = pendingTask ?: return
        if (recovering) return
        val answer = raw.trim()
        if (answer.isEmpty()) {
            toast("请输入回答")
            return
        }
        val body = JSONObject().apply {
            put("taskId", t.taskId)
            put("answer", answer)
            put("answers", JSONObject())
        }
        runRecoverStream(t, "/api/ai/answer", body)
    }

    /** 继续未完成任务：读 approve/answer 的 SSE，把文本与命令输出追加为一条助手消息，再按新状态刷新恢复点。 */
    private fun runRecoverStream(task: RecoveredTask, path: String, body: JSONObject) {
        val my = ++recoverSeq
        recovering = true
        recoverError = null
        recoverStatus = "正在连接…"
        val sid = task.sessionId
        recoverJob = scope.launch {
            val cfg = buildCfg(sid)
            val lines = StringBuilder()
            // 续跑/挂回期间把文字与命令输出实时写进对话（节流 120ms），不再等流结束才一次性冒出
            val baseMessages = controller.state.value.messages
            val liveId = "reclive-$my"
            var liveShown = false
            var lastUiAt = 0L
            fun renderLive(force: Boolean = false) {
                val text = lines.toString()
                if (text.isEmpty()) return
                val now = System.currentTimeMillis()
                if (!force && now - lastUiAt < 120) return
                lastUiAt = now
                liveShown = true
                val msg = Message(
                    id = liveId,
                    role = Role.ASSISTANT,
                    parts = listOf(TextPart(id = "$liveId-t", text = text)),
                    createdAt = now,
                )
                controller.updateExternal(baseMessages + msg)
            }
            var nextApproval: JSONObject? = null
            var nextQuestion: JSONObject? = null
            var doneState = ""
            var failure: String? = null
            var needProbe = false
            try {
                try {
                    LinrenSse.stream(cfg, path, body) { ev ->
                        if (my == recoverSeq && sid == activeSid) {
                            when (ev.optString("type")) {
                                "text" -> recoverStatus = ev.optString("chunk").trim().takeLast(60).ifBlank { "正在生成…" }
                                "reasoning" -> recoverStatus = "思考中…"
                                "cmd_log" -> recoverStatus = when (ev.optString("phase")) {
                                    "start" -> "$ ${ev.optString("cmd")}".take(60)
                                    "running" -> "运行中（${ev.optInt("elapsedSec", 0)}s）：${ev.optString("cmd")}".take(60)
                                    else -> if (ev.optBoolean("ok", true)) "命令已完成" else "命令失败，分析中…"
                                }
                                "meta" -> recoverStatus = "正在执行…"
                            }
                        }
                        when (ev.optString("type")) {
                            "text" -> {
                                val c = ev.optString("chunk")
                                if (c.isNotEmpty()) {
                                    lines.append(c)
                                    renderLive()
                                }
                            }
                            "cmd_log" -> {
                                val phase = ev.optString("phase")
                                val cmd = ev.optString("cmd")
                                if (phase == "start") {
                                    appendCmd("cmd", "$ $cmd")
                                    if (lines.isNotEmpty() && !lines.endsWith("\n")) lines.append("\n")
                                    lines.append("\n```\n$ ").append(cmd).append("\n")
                                    renderLive()
                                } else if (phase == "running") {
                                    // 长命令心跳：只更新状态条，不重复往正文里写命令
                                } else {
                                    val out = ev.optString("output").ifBlank { ev.optString("summary") }
                                    if (out.isNotBlank()) {
                                        lines.append(out.trimEnd()).append("\n")
                                        appendCmd(if (ev.optBoolean("ok", true)) "out" else "err", out.trimEnd())
                                    }
                                    lines.append("```\n")
                                    appendCmd("dim", if (ev.optBoolean("ok", true)) "# 完成" else "# 失败")
                                    renderLive(force = true)
                                }
                            }
                            "approval" -> nextApproval = ev
                            "question" -> nextQuestion = ev
                            "error" -> failure = ev.optString("message").ifBlank { "任务失败" }
                            "done" -> doneState = ev.optString("state").uppercase()
                        }
                        true
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    failure = e.message ?: "连接中断"
                }
                if (my != recoverSeq) return@launch
                if (sid == activeSid) {
                    val text = lines.toString().trim()
                    if (text.isNotEmpty()) {
                        // 用最终消息替换实时占位，保持与历史消息一致
                        if (liveShown) replaceRecoverLive(baseMessages, liveId, text) else appendAssistantMessage(text)
                    } else if (liveShown) {
                        controller.updateExternal(baseMessages)
                    }
                    val na = nextApproval
                    val nq = nextQuestion
                    val stillWaiting = na != null || nq != null ||
                        doneState == "WAITING_INPUT" || doneState == "WAITING_ANSWER"
                    when {
                        stillWaiting -> {
                            val prev = pendingTask ?: task
                            pendingTask = when {
                                na != null -> prev.copy(
                                    state = "WAITING_INPUT",
                                    cmd = na.optString("cmd"),
                                    purpose = na.optString("purpose"),
                                    toolName = na.optString("toolName").ifBlank { "exec" },
                                    approvalId = na.optString("approvalId"),
                                    argsHash = na.optString("argsHash"),
                                )
                                nq != null -> prev.copy(
                                    state = "WAITING_ANSWER",
                                    question = nq.optString("question"),
                                    options = parseQuestionOptions(nq),
                                    cmd = "",
                                    purpose = "",
                                    toolName = "exec",
                                    approvalId = "",
                                    argsHash = "",
                                )
                                else -> prev.copy(
                                    state = doneState.ifBlank { "WAITING_INPUT" },
                                    cmd = "",
                                    purpose = "",
                                    toolName = "exec",
                                    approvalId = "",
                                    argsHash = "",
                                )
                            }
                            recoverError = failure ?: "任务还需要进一步确认，请继续处理"
                        }
                        failure != null -> {
                            val failMsg: String = failure.orEmpty()
                            recoverError = failMsg
                            // 点「继续」失败必须有看得见的反馈（提示条里只显示一行，错误可能是 400 原文）
                            toast("继续失败：" + failMsg.replace(Regex("\\s+"), " ").take(90))
                            needProbe = true
                        }
                        doneState == "DONE" || doneState.isBlank() -> {
                            store.clearPendingTaskId(task.sessionId)
                            pendingTask = null
                            recoverOpen = false
                            toast("任务已完成")
                        }
                        doneState == "CANCELLED" || doneState == "FAILED" -> {
                            // 保留断点：刷新恢复条，方便再次「继续」或取消
                            needProbe = true
                            toast(if (doneState == "CANCELLED") "任务已暂停，可再点「继续」" else "任务中断，可调大上限后继续")
                        }
                        else -> needProbe = true
                    }
                } else {
                    needProbe = true
                }
            } finally {
                if (my == recoverSeq) {
                    recovering = false
                    recoverStatus = ""
                    recoverJob = null
                }
            }
            if (needProbe && my == recoverSeq) probePendingTask()
        }
    }

    private fun appendAssistantMessage(text: String) {
        val st = controller.state.value
        if (st.isBusy) return
        val now = System.currentTimeMillis()
        val m = Message(
            id = "rec-" + now.toString(36),
            role = Role.ASSISTANT,
            parts = listOf(TextPart(id = "rec-t-$now", text = text)),
            createdAt = now,
        )
        controller.load(st.messages + m)
        flushActive()
    }

    /** 把续跑实时占位消息替换成最终文本消息（避免占位与最终文本同时出现）。 */
    private fun replaceRecoverLive(base: List<Message>, liveId: String, text: String) {
        val now = System.currentTimeMillis()
        val m = Message(
            id = "rec-" + now.toString(36),
            role = Role.ASSISTANT,
            parts = listOf(TextPart(id = "rec-t-$now", text = text)),
            createdAt = now,
        )
        controller.updateExternal(base + m)
        flushActive()
    }

    /** 断点续跑时把用户追加的新要求先落到会话消息里（与后端追加的 user 指令对应）。 */
    private fun appendUserMessage(text: String) {
        val st = controller.state.value
        if (st.isBusy) return
        val now = System.currentTimeMillis()
        val m = Message(
            id = "usr-" + now.toString(36),
            role = Role.USER,
            parts = listOf(TextPart(id = "usr-t-$now", text = text)),
            createdAt = now,
        )
        controller.load(st.messages + m)
        flushActive()
    }

    /** 解析 /api/workspace/preview-html / combine 的返回并打开预览页。 */
    fun showPreviewFromResult(cfg: LinrenConfig, r: JSONObject, title: String): Boolean {
        val dir = r.optString("previewDir").trimEnd('/').substringAfterLast('/')
        val file = r.optString("entry").ifBlank { "index.html" }.trimStart('/')
        if (dir.isBlank()) {
            toast("预览失败：未返回预览目录")
            return false
        }
        val warns = ArrayList<String>()
        val missingArr = r.optJSONArray("missingAssets")
        if (missingArr != null && missingArr.length() > 0) {
            val names = (0 until missingArr.length()).take(6).map { missingArr.optString(it) }
                .filter { it.isNotBlank() }
            val more = if (missingArr.length() > names.size) " 等 ${missingArr.length()} 项" else ""
            warns.add("缺少页面资源：" + names.joinToString("、") + more + "（页面可能空白或样式丢失）")
        }
        preview = PreviewTarget(
            dir = dir,
            file = file,
            title = title.ifBlank { file },
            url = previewUrlOf(cfg, dir, file),
            cfg = cfg,
            warnings = warns,
        )
        return true
    }

    /**
     * 导入 HTML / ZIP / HTML+ZIP 后自动合并并打开预览：不用等 AI、也不用再点产物卡，
     * 导入完即可在应用内实机测试；AI 仍会按用户诉求继续修改工作区文件。
     */
    fun maybeAutoPreview(uploaded: List<UploadedAttachment>) {
        val html = uploaded.firstOrNull { isHtmlName(it.name) }
        val zip = uploaded.firstOrNull { it.name.lowercase().endsWith(".zip") }
        if (html == null && zip == null) return
        val sid = activeSid
        scope.launch {
            val cfg = buildCfg(sid)
            try {
                val r = if (zip != null) {
                    LinrenHttp.postJson(cfg, "/api/workspace/combine", JSONObject().apply {
                        put("zipRel", zip.rel)
                        put("htmlRel", html?.rel ?: "")
                        put("dest", "work")
                    }, 90_000)
                } else {
                    LinrenHttp.postJson(cfg, "/api/workspace/preview-html", JSONObject().apply {
                        put("rel", html!!.rel)
                        put("dest", "work")
                    }, 30_000)
                }
                if (sid != activeSid) return@launch
                if (r.optBoolean("ok")) {
                    showPreviewFromResult(cfg, r, html?.name ?: zip?.name ?: "预览")
                } else {
                    toast("预览失败：" + r.optString("error").ifBlank { "未知错误" })
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                toast("预览失败：${e.message ?: "未知错误"}")
            }
        }
    }

    /**
     * 打开 HTML 预览：产物卡 / 工作区列表 / 文件页的「预览」按钮统一走这里。
     * - 已经在 preview 目录里的文件：直接拼 /api/preview/<dir>/<file> 打开；
     * - 工作区（work/inbox）里的 HTML：先调 /api/workspace/preview-html 生成预览目录再打开。
     */
    fun openPreview(rel: String, dest: String = "work") {
        val clean = rel.trim().trimStart('/')
        if (clean.isEmpty() || clean.contains("..")) {
            toast("无效的预览路径")
            return
        }
        val cfg = buildCfg()
        val inPreview = clean.indexOf("/preview/")
        val previewRel = when {
            dest == "preview" -> clean
            inPreview >= 0 -> clean.substring(inPreview + "/preview/".length)
            else -> null
        }
        if (previewRel != null) {
            val dir = previewRel.substringBefore('/')
            val file = previewRel.substringAfter('/', "index.html")
            if (dir.isNotBlank() && file.isNotBlank()) {
                preview = PreviewTarget(
                    dir = dir,
                    file = file,
                    title = file.substringAfterLast('/'),
                    url = previewUrlOf(cfg, dir, file),
                    cfg = cfg,
                )
                return
            }
        }
        scope.launch {
            try {
                val r = LinrenHttp.postJson(
                    cfg, "/api/workspace/preview-html",
                    JSONObject().apply {
                        put("rel", clean)
                        put("dest", dest)
                    }, 20_000,
                )
                if (!r.optBoolean("ok")) {
                    toast("预览失败：" + r.optString("error").ifBlank { "未知错误" })
                    return@launch
                }
                showPreviewFromResult(cfg, r, clean.substringAfterLast('/'))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                toast("预览失败：${e.message ?: "未知错误"}")
            }
        }
    }

    /**
     * 关闭预览页后的闭环：预览页里的权限结果/JS 报错已由 LinrenHost 桥实时回传后端，
     * 这里查一次报告——判定为 denied / error 且本会话空闲时，自动把测试结果交给 AI
     * 读报告并修复（同一份报告只自动触发一次；AI 忙或已切走会话则不打扰）。
     */
    fun onPreviewClosed(target: PreviewTarget) {
        val cfg = target.cfg
        if (cfg.sessionId != activeSid || mode != HomeMode.AI) return
        scope.launch {
            delay(500)
            val res = runCatching {
                val path = "/api/workspace/preview-report?dir=" +
                    java.net.URLEncoder.encode(target.dir, "UTF-8")
                LinrenHttp.getJson(cfg, path)
            }.getOrNull() ?: return@launch
            if (!res.optBoolean("ok", false)) return@launch
            // 用户已对这份问题点过「不管了」：不再弹确认条追问修复
            if (res.optBoolean("dismissed", false)) return@launch
            val verdict = res.optString("verdict")
            if (verdict != "denied" && verdict != "error" && verdict != "layout_issue") return@launch
            val key = target.dir + ":" + res.optLong("updatedAt", 0)
            if (key == lastPreviewAutoFix) return@launch
            if (activeSid != cfg.sessionId || mode != HomeMode.AI) return@launch
            val st = controller.state.value
            if (st.isBusy || st.inputRequests.isNotEmpty() || lastPendingApproval(st.messages) != null) {
                toast("预览检测到问题；等当前任务结束后可再点预览查看")
                return@launch
            }
            val deniedArr = res.optJSONArray("denied")
            val deniedNames = if (deniedArr != null) {
                (0 until deniedArr.length()).mapNotNull { deniedArr.optString(it).takeIf { n -> n.isNotBlank() } }
            } else emptyList()
            val errArr = res.optJSONArray("errors")
            val errText = if (errArr != null) errArr.optString(0) else ""
            val issueArr = res.optJSONArray("layoutIssues")
            val issueText = if (issueArr != null && issueArr.length() > 0) {
                issueArr.optJSONObject(0)?.optString("message").orEmpty()
            } else ""
            val brief = buildString {
                append("【预览测试反馈】预览目录 ").append(target.dir)
                append("，判定 ").append(verdict)
                if (deniedNames.isNotEmpty()) append("，被拒权限：").append(deniedNames.joinToString("、"))
                if (errText.isNotBlank()) append("，页面错误：").append(errText.take(120))
                if (issueText.isNotBlank()) append("，布局问题：").append(issueText.take(120))
            }
            // 不再自动把测试结果交给 AI：先弹确认，用户点「确认修复」才发送；取消就停。
            lastPreviewAutoFix = key
            previewFixPrompt = PreviewFixPrompt(
                dir = target.dir,
                verdict = verdict,
                key = key,
                brief = brief,
                detail = listOf(errText, issueText).filter { it.isNotBlank() }.joinToString("；").take(160),
            )
            toast("预览检测到问题，请确认是否让 AI 修复")
        }
    }

    /** 用户确认修复预览：带 previewFix 标记发送，AI 才读取报告并修复。 */
    fun confirmPreviewFix() {
        val prompt = previewFixPrompt ?: return
        previewFixPrompt = null
        val st = controller.state.value
        if (st.isBusy || st.inputRequests.isNotEmpty() || lastPendingApproval(st.messages) != null) {
            toast("当前任务进行中，稍后再确认修复")
            return
        }
        nextPreviewFix = true
        sendAi(
            "${prompt.brief}。用户已确认修复：请调用 workspace.preview_report（dir=\"${prompt.dir}\"）查看完整事件，" +
                "按报告修复源码并重新生成预览，改完提示我重新点「预览」验证。",
            emptyList(),
        )
    }

    /** 用户取消修复预览（点「不管了」）：关掉确认条，并告诉后端忽略这份报告，AI 之后不再每轮追问。 */
    fun dismissPreviewFix() {
        val p = previewFixPrompt
        previewFixPrompt = null
        if (p != null) {
            val cfg = buildCfg()
            scope.launch {
                runCatching {
                    LinrenHttp.postJson(cfg, "/api/workspace/preview-dismiss", JSONObject().apply {
                        put("dir", p.dir)
                    }, 8000)
                }
            }
        }
        toast("已忽略本次预览问题，AI 不会再追问修复")
    }

    /** 本机预览静态地址：<origin>/api/preview/<dir>/<file>（逐段 URL 编码，保留子目录层级）。 */
    private fun previewUrlOf(cfg: LinrenConfig, dir: String, file: String): String {
        fun enc(seg: String): String = java.net.URLEncoder.encode(seg, "UTF-8").replace("+", "%20")
        val filePath = file.split('/').filter { it.isNotEmpty() }.joinToString("/") { enc(it) }
        return cfg.origin + "/api/preview/" + enc(dir) + "/" + filePath
    }

    fun refreshWorkspace() {
        scope.launch {
            runCatching {
                LinrenHttp.getJson(buildCfg(), "/api/workspace/list?dest=work&sessionId=" + activeSid)
            }.onSuccess { json ->
                val files = ArrayList<WorkspaceFile>()
                json.optJSONArray("files")?.let { arr ->
                    for (i in 0 until arr.length()) {
                        val o = arr.optJSONObject(i) ?: continue
                        val path = o.optString("path").ifBlank { o.optString("name") }
                        if (path.isBlank()) continue
                        files.add(
                            WorkspaceFile(
                                path = path,
                                isDir = o.optBoolean("isDir"),
                                size = o.optLong("size", 0L),
                                mtime = o.optLong("mtime", 0L),
                            )
                        )
                    }
                }
                workspaceFiles = files
                fileCount = files.size
            }
        }
    }

    // ------------------------------------------------------------------ 杂项

    fun toast(msg: String) {
        Toast.makeText(host.applicationContext, msg, Toast.LENGTH_SHORT).show()
    }

    fun copyText(text: String, tip: String) {
        runCatching {
            val cm = host.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText("linren", text))
            toast(tip)
        }
    }

}

internal fun fmtTime(ts: Long): String =
    if (ts <= 0) "--:--" else SimpleDateFormat("MM-dd HH:mm", Locale.getDefault()).format(Date(ts))

internal fun fmtSize(n: Long): String = when {
    n >= 1048576 -> String.format(Locale.US, "%.1fMB", n / 1048576.0)
    n >= 1024 -> String.format(Locale.US, "%.1fKB", n / 1024.0)
    else -> "${n}B"
}

internal fun shortName(s: String, max: Int): String =
    if (s.length <= max) s else s.take(max - 1) + "…"

// ---------------------------------------------------------------------------- 根

@Composable
internal fun LinrenHomeRoot(host: MainActivity) {
    // 进程内单例状态：退出界面/切后台不销毁对话与在跑任务，重新打开直接接回同一条流
    val state = remember { LinrenHomeState.obtain(host) }
    DisposableEffect(host) { onDispose { state.detach(host) } }
    LaunchedEffect(Unit) {
        while (true) {
            state.refreshStatus()
            state.refreshWorkspace()
            state.probePendingTask()
            delay(8000)
        }
    }
    val cfg = state.buildCfg()
    AiElementsTheme(darkTheme = true, dynamicColor = false, colorScheme = LinrenDarkColors) {
        ProvideAiElementStyle(AiElementStyles.mist()) {
            LinrenRenderers(cfg, onPreview = { rel, dest -> state.openPreview(rel, dest) }) {
                key(state.controller) {
                    HomeScreen(state)
                }
            }
        }
    }
}

@Composable
private fun HomeScreen(state: LinrenHomeState) {
    val controller = state.controller
    val chatState by controller.state.collectAsState()

    // 每轮结束 / 消息变化时落盘（重启后能恢复历史文本）
    LaunchedEffect(chatState.status, chatState.messages.size) {
        if (!chatState.isBusy && chatState.messages.isNotEmpty()) state.flushActive()
    }
    // 启动即探测是否有上次未完成的 AI 任务
    LaunchedEffect(Unit) { state.probePendingTask() }

    Surface(Modifier.fillMaxSize(), color = PgBg) {
        Box(Modifier.fillMaxSize().background(PgBg)) {
            Column(Modifier.fillMaxSize().imePadding()) {
                TopBar(state)
                StatusPills(state, chatState)

                Box(Modifier.weight(1f).fillMaxWidth()) {
                    if (state.cmdOpen) {
                        CmdPanel(state)
                    } else {
                        Column(Modifier.fillMaxSize()) {
                            val rt = state.pendingTask
                            if (rt != null && !chatState.isBusy) RecoverBanner(state, rt)
                            state.previewFixPrompt?.let { PreviewFixBanner(state, it) }
                            ChatArea(state, chatState)
                        }
                    }
                }

                val pendingInput = chatState.inputRequests.lastOrNull()
                val pendingApproval = remember(chatState.messages) { lastPendingApproval(chatState.messages) }
                pendingInput?.let { QuestionBubblePanel(request = it, controller = controller) }
                pendingApproval?.let { ApprovalBubblePanel(part = it, controller = controller) }

                QuickStrip(state)
                WorkspaceBar(state)

                if (chatState.isBusy || state.recovering) {
                    val liveProgress = remember(chatState.messages) { latestProgress(chatState.messages) }
                    val statusText = if (state.recovering) {
                        "正在从断点继续…" + state.recoverStatus.takeIf { it.isNotBlank() }?.let { " · $it" }.orEmpty()
                    } else {
                        when {
                            pendingInput != null -> "AI 正在等你回答…"
                            pendingApproval != null -> "AI 正在等你确认…"
                            liveProgress != null -> listOf(liveProgress.first, liveProgress.second)
                                .filter { it.isNotBlank() }.joinToString(" · ")
                            chatState.status == ChatStatus.SUBMITTED -> "AI 正在思考…"
                            else -> "AI 正在执行…"
                        }
                    }
                    TaskStrip(
                        text = statusText,
                        onStop = { if (state.recovering) state.recoverCancel() else state.stop() },
                        onView = { state.cmdOpen = true },
                        onThink = {
                            state.thinkingText = if (state.recovering) {
                                state.recoverStatus.ifBlank { "（正在从断点继续）" }
                            } else {
                                state.thinkingSnapshot().ifBlank { "（暂无内容）" }
                            }
                        },
                    )
                }

                Footer(state, chatState)
            }

            if (state.plusOpen) PlusMenu(state)
            if (state.drawerOpen) DrawerOverlay(state)
            if (state.sessionsOpen) SessionsOverlay(state)
            if (state.settingsOpen) SettingsOverlay(state)
            if (state.configOpen) AiConfigOverlay(state)
            if (state.ws.open) WorkspacePage(state)
            state.preview?.let { target ->
                PreviewOverlay(target = target, onClose = {
                    state.preview = null
                    state.onPreviewClosed(target)
                })
            }
            if (state.thinkingText != null) {
                ThinkingOverlay(state.thinkingText ?: "") { state.thinkingText = null }
            }
            if (state.recoverOpen) {
                state.pendingTask?.let { RecoverOverlay(state, it) }
            }
            state.wsPick?.let { WorkspaceTargetPickOverlay(state, it) }

            // 系统返回键逐级关闭原生浮层/页面（替代原 WebView 浮层的 onAndroidBack）
            BackHandler(enabled = state.wsPick != null || state.preview != null || state.ws.open ||
                state.recoverOpen || state.thinkingText != null || state.configOpen ||
                state.settingsOpen || state.sessionsOpen || state.drawerOpen || state.plusOpen) {
                when {
                    state.wsPick != null -> state.cancelWsPick()
                    state.preview != null -> state.preview = null
                    state.ws.open -> if (state.ws.file != null) state.ws.backToBrowser() else state.ws.close()
                    state.recoverOpen -> state.recoverOpen = false
                    state.thinkingText != null -> state.thinkingText = null
                    state.configOpen -> state.configOpen = false
                    state.settingsOpen -> if (state.settingsDetail != null) state.settingsDetail = null else state.settingsOpen = false
                    state.sessionsOpen -> state.sessionsOpen = false
                    state.drawerOpen -> state.drawerOpen = false
                    state.plusOpen -> state.plusOpen = false
                }
            }
        }
    }
}

@Composable
private fun ChatArea(state: LinrenHomeState, chatState: ChatState) {
    if (chatState.messages.isEmpty() && !chatState.isBusy) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("问点什么，或点左下角 + 打开功能菜单", color = PgMute, fontSize = 12.5.sp)
        }
    } else {
        Conversation(
            state = chatState,
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 8.dp),
            onRegenerate = state.controller::regenerate,
            onDismissError = state.controller::dismissError,
            onSelectVersion = state.controller::selectVersion,
            onRestoreCheckpoint = state.controller::restoreCheckpoint,
        )
    }
}

// ---------------------------------------------------------------------------- 顶栏 / 状态胶囊

@Composable
private fun TopBar(state: LinrenHomeState) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            Modifier.size(40.dp).clip(CircleShape).background(PgCard)
                .clickable { state.drawerOpen = true },
            contentAlignment = Alignment.Center,
        ) {
            Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
                Box(Modifier.width(16.dp).height(2.dp).background(PgText))
                Box(Modifier.width(16.dp).height(2.dp).background(PgText))
            }
        }
        Spacer(Modifier.weight(1f))
        Row(
            modifier = Modifier.clip(RoundedCornerShape(999.dp)).background(PgCard)
                .clickable { state.toggleMode() }
                .padding(horizontal = 16.dp, vertical = 9.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(7.dp),
        ) {
            Text(
                if (state.mode == HomeMode.AI) "AI模式" else "指令模式",
                color = PgText,
                fontSize = 13.sp,
                fontWeight = FontWeight.Medium,
            )
            Dot(if (state.mode == HomeMode.AI) PgBlue else PgGreen)
        }
        Spacer(Modifier.weight(1f))
        Box(
            Modifier.size(40.dp).clip(CircleShape).background(if (state.cmdOpen) PgCard3 else PgCard)
                .clickable { state.cmdOpen = !state.cmdOpen },
            contentAlignment = Alignment.Center,
        ) {
            Text(">_", color = PgText, fontFamily = FontFamily.Monospace, fontSize = 12.sp, fontWeight = FontWeight.Bold)
        }
    }
}

@Composable
internal fun Dot(color: Color, size: Int = 7) {
    Box(Modifier.size(size.dp).clip(CircleShape).background(color))
}

@Composable
private fun StatusPills(state: LinrenHomeState, chatState: ChatState) {
    val roleText = when {
        chatState.inputRequests.isNotEmpty() -> "模型：等待回答"
        chatState.isBusy -> "模型：运行中"
        else -> "模型：空闲"
    }
    val roleColor = when {
        chatState.inputRequests.isNotEmpty() -> Color(0xFFF59E0B)
        chatState.isBusy -> PgBlue
        else -> PgGray
    }
    Row(
        modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState())
            .padding(horizontal = 14.dp).padding(bottom = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        // 三项连接状态分开判定：guest（guest 侧 status）/ agent（协议栈）/ http（本机 HTTP）
        StatusPill("guest connected", if (state.statusGuest) PgGreen else PgGray) { state.refreshStatus() }
        StatusPill("agent connected", if (state.statusAgent) PgGreen else PgGray) { state.refreshStatus() }
        StatusPill("http ok", if (state.statusHttp) PgGreen else PgGray) { state.refreshStatus() }
        StatusPill(
            if (state.mode == HomeMode.AI) "发送至 AI对话" else "发送至 命令行",
            if (state.mode == HomeMode.AI) PgBlue else PgGreen,
        ) { state.toggleMode() }
        Row(
            modifier = Modifier.clip(RoundedCornerShape(999.dp)).background(Color(0xFF18191B))
                .clickable { state.refreshStatus() }
                .padding(horizontal = 10.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(roleText, color = Color(0xFFD4D4D8), fontSize = 11.sp)
            Dot(roleColor)
        }
    }
}

@Composable
private fun StatusPill(text: String, dotColor: Color, onClick: (() -> Unit)? = null) {
    val base = Modifier.clip(RoundedCornerShape(999.dp)).background(Color(0xFF18191B))
        .then(if (onClick != null) Modifier.clickable { onClick() } else Modifier)
        .padding(horizontal = 10.dp, vertical = 4.dp)
    Row(
        modifier = base,
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Text(text, color = PgText, fontSize = 11.sp, maxLines = 1)
        Dot(dotColor)
    }
}

// ---------------------------------------------------------------------------- 快捷指令 / 工作区行

@Composable
private fun QuickStrip(state: LinrenHomeState) {
    Box(Modifier.fillMaxWidth().background(PgBg)) {
        LazyRow(
            modifier = Modifier.fillMaxWidth(),
            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            items(QUICK_COMMANDS) { (label, cmd) ->
                Box(
                    Modifier.clip(RoundedCornerShape(999.dp)).background(PgCard)
                        .clickable {
                            if (label == "清空终端") {
                                state.clearCmd()
                                state.toast("已清空")
                            } else {
                                state.execCommand(cmd)
                                state.toast("已发送：$label")
                            }
                        }
                        .padding(horizontal = 12.dp, vertical = 5.dp),
                ) {
                    Text(label, color = PgText, fontSize = 11.5.sp, fontWeight = FontWeight.Medium)
                }
            }
        }
    }
    Box(Modifier.fillMaxWidth().height(1.dp).background(PgLine))
}

@Composable
private fun WorkspaceBar(state: LinrenHomeState) {
    Row(
        modifier = Modifier.fillMaxWidth().background(PgBg)
            .clickable {
                state.refreshWorkspace()
                state.ws.open(false)
            }
            .padding(horizontal = 14.dp, vertical = 5.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text("工作区: work/（${state.fileCount} 文件）", color = PgMute, fontSize = 11.sp, maxLines = 1)
    }
    Box(Modifier.fillMaxWidth().height(1.dp).background(PgLine))
}

// ---------------------------------------------------------------------------- 未完成任务恢复条 / 面板

@Composable
private fun PreviewFixBanner(state: LinrenHomeState, p: PreviewFixPrompt) {
    Surface(
        color = Color(0xFF181A1F),
        shape = RoundedCornerShape(14.dp),
        border = BorderStroke(1.dp, PgBorder),
        modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp),
    ) {
        Column(
            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 9.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Dot(Color(0xFFF59E0B), 7)
                Text(
                    "预览检测到问题（${p.verdict}），是否让 AI 检查并修复？",
                    color = PgText,
                    fontSize = 11.5.sp,
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
            }
            if (p.detail.isNotBlank()) {
                Text(
                    p.detail,
                    color = PgDim,
                    fontSize = 10.5.sp,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                MiniButton("取消") { state.dismissPreviewFix() }
                Spacer(Modifier.width(6.dp))
                MiniButton("确认修复") { state.confirmPreviewFix() }
            }
        }
    }
}

@Composable
private fun RecoverBanner(state: LinrenHomeState, t: RecoveredTask) {
    val title = when (t.kind) {
        "approval" -> "上次任务等待审批：${shortName(t.cmd.ifBlank { t.toolName }, 26)}"
        "answer" -> "上次任务等待回答：${shortName(t.question.ifBlank { "需要补充信息" }, 26)}"
        "plan" -> "上次任务等待确认计划"
        "paused" -> "任务已暂停（已完成 ${t.step} 步）· 可从断点继续"
        "failed" -> "任务中断（已完成 ${t.step} 步）· " +
            if (t.errorCode == "MAX_ROUNDS" || t.errorCode == "MAX_STEPS" || t.errorCode == "STEP_LIMIT") "可调大上限后继续"
            else "可点继续"
        else -> "后台任务仍在运行（第 ${t.step} 步）· 可接回输出"
    }
    Surface(
        color = Color(0xFF181A1F),
        shape = RoundedCornerShape(14.dp),
        border = BorderStroke(1.dp, PgBorder),
        modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(start = 12.dp, end = 6.dp, top = 6.dp, bottom = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Dot(Color(0xFFF59E0B), 7)
            Text(
                title,
                color = PgText,
                fontSize = 11.5.sp,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (t.kind == "paused" || t.kind == "failed") {
                MiniButton(if (state.recovering) "继续中…" else "继续") { state.recoverResume() }
            } else {
                MiniButton(if (state.recovering) "连接中…" else "查看") { state.recoverAttach() }
            }
            MiniButton("取消") { state.recoverCancel() }
        }
    }
}

@Composable
private fun RecoverOverlay(state: LinrenHomeState, t: RecoveredTask) {
    Box(Modifier.fillMaxSize()) {
        Box(
            Modifier.fillMaxSize().background(Color(0xB8000000))
                .clickable { state.recoverOpen = false },
        )
        Column(
            Modifier.align(Alignment.BottomCenter).fillMaxWidth().imePadding()
                .heightIn(max = 560.dp)
                .clip(RoundedCornerShape(topStart = 22.dp, topEnd = 22.dp))
                .background(PgPanel).padding(16.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("继续未完成的任务", color = PgText, fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold)
                Spacer(Modifier.weight(1f))
                MiniButton("×") { state.recoverOpen = false }
            }
            Spacer(Modifier.height(4.dp))
            Text(
                "任务 ${t.taskId} · 状态 ${t.state}",
                color = PgMute,
                fontSize = 10.5.sp,
                fontFamily = FontFamily.Monospace,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Spacer(Modifier.height(10.dp))
            Column(Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState())) {
                when (t.kind) {
                    "approval" -> {
                        Text(
                            if (t.toolName == "exec") "AI 请求执行以下命令：" else "AI 请求执行工具：${t.toolName}",
                            color = PgDim,
                            fontSize = 12.sp,
                        )
                        Spacer(Modifier.height(6.dp))
                        Box(
                            Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(PgBg)
                                .padding(10.dp),
                        ) {
                            Text(
                                if (t.toolName == "exec") "$ ${t.cmd}" else t.cmd.ifBlank { t.toolName },
                                color = PgText,
                                fontSize = 12.sp,
                                fontFamily = FontFamily.Monospace,
                            )
                        }
                        if (t.purpose.isNotBlank()) {
                            Spacer(Modifier.height(6.dp))
                            Text(t.purpose, color = PgDim, fontSize = 11.5.sp)
                        }
                    }
                    "answer" -> {
                        Text("AI 在等你的回答：", color = PgDim, fontSize = 12.sp)
                        Spacer(Modifier.height(6.dp))
                        Text(
                            t.question.ifBlank { "（无题干）" },
                            color = PgText,
                            fontSize = 13.sp,
                            lineHeight = 19.sp,
                        )
                        if (t.options.isNotEmpty()) {
                            Spacer(Modifier.height(8.dp))
                            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                t.options.forEach { opt ->
                                    Box(
                                        Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(PgCard)
                                            .clickable { state.recoverAnswer = opt }
                                            .padding(horizontal = 10.dp, vertical = 8.dp),
                                    ) {
                                        Text(opt, color = PgText, fontSize = 12.sp)
                                    }
                                }
                            }
                        }
                    }
                    "plan" -> {
                        Text(
                            "任务停在计划确认：输入「确认执行」继续，或输入「取消计划」，也可以直接取消任务。",
                            color = PgDim,
                            fontSize = 12.sp,
                            lineHeight = 19.sp,
                        )
                    }
                    "paused" -> {
                        Text(
                            "任务已暂停（已完成 ${t.step} 步）。点「继续」会从断点接着跑，不重跑已完成的步骤。",
                            color = PgDim,
                            fontSize = 12.sp,
                            lineHeight = 19.sp,
                        )
                    }
                    "failed" -> {
                        Text(
                            "任务在执行中中断（已完成 ${t.step} 步）。点「继续」会从断点接着跑；若是上限中断，可在「上限与预算」调大后继续。",
                            color = PgDim,
                            fontSize = 12.sp,
                            lineHeight = 19.sp,
                        )
                    }
                    else -> {
                        Text(
                            "任务仍在后台运行（已完成 ${t.step} 步）。点「查看实时输出」接回当前任务流，或取消任务。",
                            color = PgDim,
                            fontSize = 12.sp,
                            lineHeight = 19.sp,
                        )
                    }
                }
                state.recoverError?.let { err ->
                    Spacer(Modifier.height(8.dp))
                    Text(err, color = Color(0xFFFCA5A5), fontSize = 11.5.sp)
                }
            }
            if (t.needsAnswer) {
                Spacer(Modifier.height(10.dp))
                Row(
                    modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(999.dp)).background(PgCard)
                        .padding(horizontal = 12.dp, vertical = 9.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    SearchField(
                        value = state.recoverAnswer,
                        onValueChange = { state.recoverAnswer = it },
                        placeholder = if (t.kind == "plan") "确认执行 / 取消计划" else "输入回答…",
                        modifier = Modifier.weight(1f),
                    )
                }
            }
            Spacer(Modifier.height(10.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                when (t.kind) {
                    "approval" -> {
                        Button(
                            onClick = { state.recoverApprove(true) },
                            enabled = !state.recovering,
                            shape = RoundedCornerShape(999.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = PgAccent, contentColor = Color.White),
                        ) { Text(if (state.recovering) "执行中…" else "允许执行", fontSize = 12.5.sp) }
                        Button(
                            onClick = { state.recoverApprove(false) },
                            enabled = !state.recovering,
                            shape = RoundedCornerShape(999.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = PgCard3, contentColor = Color.White),
                        ) { Text("拒绝", fontSize = 12.5.sp) }
                    }
                    "answer", "plan" -> {
                        Button(
                            onClick = { state.recoverSubmitAnswer(state.recoverAnswer) },
                            enabled = !state.recovering && state.recoverAnswer.isNotBlank(),
                            shape = RoundedCornerShape(999.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = PgAccent, contentColor = Color.White),
                        ) { Text(if (state.recovering) "提交中…" else "提交回答", fontSize = 12.5.sp) }
                    }
                    "paused", "failed" -> {
                        Button(
                            onClick = { state.recoverResume() },
                            enabled = !state.recovering,
                            shape = RoundedCornerShape(999.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = PgAccent, contentColor = Color.White),
                        ) { Text(if (state.recovering) "继续中…" else "从断点继续", fontSize = 12.5.sp) }
                    }
                    else -> {
                        Button(
                            onClick = { state.recoverAttach() },
                            enabled = !state.recovering,
                            shape = RoundedCornerShape(999.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = PgAccent, contentColor = Color.White),
                        ) { Text(if (state.recovering) "连接中…" else "查看实时输出", fontSize = 12.5.sp) }
                        MiniButton("刷新状态") { state.probePendingTask() }
                    }
                }
                Spacer(Modifier.weight(1f))
                Button(
                    onClick = { state.recoverCancel() },
                    shape = RoundedCornerShape(999.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = PgCard3, contentColor = Color.White),
                ) { Text("取消任务", fontSize = 12.5.sp) }
            }
        }
    }
}

// ---------------------------------------------------------------------------- 底部输入栏

@Composable
private fun Footer(state: LinrenHomeState, chatState: ChatState) {
    val isShell = state.mode == HomeMode.SHELL
    val submit = { if (state.send(state.input)) state.input = "" }
    Box(Modifier.fillMaxWidth().background(PgBg).padding(horizontal = 14.dp, vertical = 8.dp)) {
        Column(
            modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(24.dp)).background(PgPanel)
                .padding(horizontal = 6.dp, vertical = 6.dp),
        ) {
            // 已选文件只在这里做待发送预览（不进入对话）：可先看文件名/类型/大小，再打字加诉求一起发出
            if (state.attachments.isNotEmpty() || (state.uploading && state.uploadNote.isNotBlank())) {
                AttachmentPreview(state)
            }
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.Bottom) {
                Box(
                    Modifier.size(36.dp).clip(CircleShape).background(PgCard3)
                        .clickable { state.plusOpen = !state.plusOpen },
                    contentAlignment = Alignment.Center,
                ) {
                    Text("+", color = PgText, fontSize = 22.sp, lineHeight = 22.sp)
                }
                Spacer(Modifier.width(6.dp))
                if (isShell) {
                    BasicTextField(
                        value = state.cmdPrefix,
                        onValueChange = { v -> state.cmdPrefix = v.take(16).ifBlank { "$" } },
                        singleLine = true,
                        textStyle = TextStyle(color = Color(0xFFA1A1AA), fontSize = 13.sp, fontFamily = FontFamily.Monospace),
                        cursorBrush = SolidColor(PgAccent),
                        modifier = Modifier.width(26.dp),
                    )
                    Spacer(Modifier.width(4.dp))
                }
                BasicTextField(
                    value = state.input,
                    onValueChange = { state.input = it },
                    // 多行自动换行 + 内部纵向滚动：长输入不再被横向裁掉、也无需在看不见的尾部盲改
                    singleLine = false,
                    maxLines = 6,
                    textStyle = TextStyle(color = PgText, fontSize = 13.5.sp, lineHeight = 19.sp),
                    cursorBrush = SolidColor(PgAccent),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Default),
                    modifier = Modifier.weight(1f).heightIn(min = 36.dp, max = 132.dp)
                        .padding(horizontal = 4.dp, vertical = 8.dp),
                    decorationBox = { inner ->
                        Box(contentAlignment = Alignment.TopStart) {
                            if (state.input.isEmpty()) {
                                Text(
                                    text = when {
                                        chatState.inputRequests.isNotEmpty() -> "可以直接输入你的回答…"
                                        isShell -> "直接输入 shell 命令..."
                                        state.attachments.isNotEmpty() -> "输入你的要求，和文件一起发送…"
                                        else -> "询问 LinRen 或描述需求..."
                                    },
                                    color = PgMute,
                                    fontSize = 13.5.sp,
                                    maxLines = 2,
                                )
                            }
                            inner()
                        }
                    },
                )
                Box(
                    Modifier.size(36.dp).clip(CircleShape).background(PgAccent).clickable { submit() },
                    contentAlignment = Alignment.Center,
                ) {
                    Text("↑", color = PgText, fontSize = 17.sp, fontWeight = FontWeight.Bold)
                }
            }
        }
    }
}

/** 输入框内的待发送文件预览卡（参考样式）：图标 + 截断文件名 + 类型|大小 + 右上角 ×，仅预览不发送。 */
@Composable
private fun AttachmentPreview(state: LinrenHomeState) {
    Column(
        Modifier.fillMaxWidth().padding(start = 2.dp, end = 2.dp, top = 2.dp, bottom = 4.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        state.attachments.forEach { a ->
            val ext = a.name.substringAfterLast('.', "").lowercase().ifBlank { "file" }
            Row(
                Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(PgCard2)
                    .padding(start = 10.dp, end = 8.dp, top = 9.dp, bottom = 9.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    Modifier.size(38.dp).clip(RoundedCornerShape(9.dp))
                        .background(if (a.isZip) Color(0xFF0EA5A4) else Color(0xFF3B82F6)),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(if (a.isZip) "🗜" else "▤", color = Color.White, fontSize = 15.sp)
                }
                Spacer(Modifier.width(10.dp))
                Column(Modifier.weight(1f)) {
                    Text(
                        shortName(a.name, 26),
                        color = PgText,
                        fontSize = 13.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        "$ext | ${fmtSize(a.size)}",
                        color = PgMute,
                        fontSize = 11.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                Box(
                    Modifier.size(22.dp).clip(CircleShape).background(PgCard3)
                        .clickable { state.removeAttachment(a.id) },
                    contentAlignment = Alignment.Center,
                ) {
                    Text("×", color = PgDim, fontSize = 13.sp)
                }
            }
        }
        if (state.uploading && state.uploadNote.isNotBlank()) {
            Row(
                modifier = Modifier.padding(horizontal = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Dot(PgBlue, 6)
                Text(state.uploadNote, color = PgDim, fontSize = 10.5.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}

// ---------------------------------------------------------------------------- + 菜单

@Composable
private fun PlusMenu(state: LinrenHomeState) {
    Box(Modifier.fillMaxSize().clickable { state.plusOpen = false })
    Column(
        modifier = Modifier.fillMaxSize().padding(start = 14.dp, bottom = 84.dp),
        verticalArrangement = Arrangement.Bottom,
    ) {
        Surface(
            modifier = Modifier.width(274.dp).heightIn(max = 500.dp),
            shape = RoundedCornerShape(22.dp),
            color = PgCard2,
            border = BorderStroke(1.dp, PgBorder),
        ) {
            Column(Modifier.verticalScroll(rememberScrollState()).padding(8.dp)) {
                PlusItem("📎", "文件", "先预览已选文件，和文字一起发送") {
                    state.plusOpen = false
                    state.host.pickFiles("attach")
                }
                val supported = state.reasoningSupported()
                PlusItem(
                    icon = "◔",
                    title = "深度思考",
                    subtitle = state.reasoningHint(),
                    dim = !supported,
                    trailing = {
                        Box(
                            Modifier.width(30.dp).height(17.dp).clip(RoundedCornerShape(999.dp))
                                .background(if (supported && state.deepThink) PgAccent else Color(0xFF3F4248))
                                .padding(2.dp),
                        ) {
                            Box(
                                Modifier.size(13.dp).clip(CircleShape).background(Color.White)
                                    .align(if (supported && state.deepThink) Alignment.CenterEnd else Alignment.CenterStart),
                            )
                        }
                    },
                ) {
                    if (!supported) {
                        state.toast(state.reasoningHint())
                    } else {
                        state.changeDeepThink(!state.deepThink)
                        state.toast(if (state.deepThink) "深度思考已开启" else "深度思考已关闭")
                    }
                }
                PlusItem("▣", "导入到工作区", "保存工程与交付物") {
                    state.plusOpen = false
                    state.host.pickFiles("workspace")
                }
                PlusItem("▤", "打开工作区", "浏览 / 编辑 / 运行 / 导出文件") {
                    state.plusOpen = false
                    state.refreshWorkspace()
                    state.ws.open(false)
                }
                PlusItem("＋", "新建会话", "确认后新建并切入") {
                    state.newSession()
                }
                PlusItem("◷", "历史会话", "搜索 / 置顶 / 重命名 / 删除") {
                    state.plusOpen = false
                    state.sessionQuery = ""
                    state.sessionsOpen = true
                }
                PlusItem("⚙", "插件", "默认携带 / AI 自生成 / 用户导入") {
                    state.openSettings("plugins")
                }
            }
        }
    }
}

@Composable
private fun PlusItem(
    icon: String,
    title: String,
    subtitle: String,
    dim: Boolean = false,
    trailing: (@Composable () -> Unit)? = null,
    onClick: () -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp))
            .clickable { onClick() }
            .padding(horizontal = 10.dp, vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Box(
            Modifier.size(32.dp).clip(CircleShape).background(PgCard3),
            contentAlignment = Alignment.Center,
        ) {
            Text(icon, color = if (dim) PgMute else PgText, fontSize = 14.sp)
        }
        Column(Modifier.weight(1f)) {
            Text(title, color = if (dim) PgMute else PgText, fontSize = 13.sp, fontWeight = FontWeight.Medium)
            Text(subtitle, color = if (dim) PgMute else PgDim, fontSize = 10.5.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        trailing?.invoke()
    }
}

// ---------------------------------------------------------------------------- 侧滑抽屉（会话列表）

@Composable
private fun DrawerOverlay(state: LinrenHomeState) {
    Box(Modifier.fillMaxSize()) {
        Box(Modifier.fillMaxSize().background(Color(0xB8000000)).clickable { state.drawerOpen = false })
        Column(
            Modifier.fillMaxHeight().widthIn(max = 340.dp).fillMaxWidth(0.84f)
                .background(PgDrawer).padding(horizontal = 14.dp, vertical = 14.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("LinRen终端", color = PgText, fontSize = 16.sp, fontWeight = FontWeight.SemiBold)
                Spacer(Modifier.weight(1f))
                Box(
                    Modifier.size(36.dp).clip(CircleShape).background(PgCard2)
                        .clickable { state.drawerOpen = false },
                    contentAlignment = Alignment.Center,
                ) {
                    Text("✕", color = PgText, fontSize = 14.sp)
                }
            }
            Spacer(Modifier.height(12.dp))
            Row(
                modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(999.dp)).background(PgCard)
                    .padding(horizontal = 14.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("🔍", fontSize = 12.sp)
                Spacer(Modifier.width(8.dp))
                SearchField(
                    value = state.drawerQuery,
                    onValueChange = { state.drawerQuery = it },
                    placeholder = "搜索会话...",
                    modifier = Modifier.weight(1f),
                )
            }
            Spacer(Modifier.height(12.dp))
            Text("历史会话（长按或右键更多操作）", color = PgMute, fontSize = 11.sp)
            Spacer(Modifier.height(4.dp))
            LazyColumn(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                items(state.sortedSessions(state.drawerQuery), key = { it.id }) { s ->
                    SessionRow(state, s)
                }
                item { Spacer(Modifier.height(6.dp)) }
            }
            Box(Modifier.fillMaxWidth().height(1.dp).background(PgCard3))
            Spacer(Modifier.height(10.dp))
            Button(
                onClick = { state.newSession() },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(999.dp),
                colors = ButtonDefaults.buttonColors(containerColor = PgAccent, contentColor = Color.White),
            ) { Text("＋ 新建会话", fontSize = 13.sp, fontWeight = FontWeight.SemiBold) }
            Spacer(Modifier.height(8.dp))
            Row(
                modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(PgCard)
                    .clickable {
                        state.openSettings()
                    }
                    .padding(horizontal = 14.dp, vertical = 11.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("⚙  设置", color = PgText, fontSize = 13.5.sp)
                Spacer(Modifier.weight(1f))
                Text("v${BuildConfig.VERSION_NAME}", color = PgDim, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
            }
        }
    }
}

@Composable
private fun SessionRow(state: LinrenHomeState, s: LinrenChatSession) {
    val active = s.id == state.activeSid
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp))
            .background(if (active) PgCard3 else Color.Transparent),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().clickable { state.switchSession(s.id) }
                .padding(start = 10.dp, end = 4.dp, top = 8.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (s.pinned) Text("📌 ", fontSize = 11.sp)
                    Text(s.title, color = PgText, fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                Text(fmtTime(s.updatedAt), color = PgMute, fontSize = 10.sp)
            }
            TextButton(
                onClick = {
                    state.editingSid = if (state.editingSid == s.id) null else s.id
                    state.editTitle = s.title
                },
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
            ) { Text("⋯", color = PgDim, fontSize = 15.sp) }
        }
        if (state.editingSid == s.id) {
            Column(Modifier.fillMaxWidth().padding(start = 10.dp, end = 10.dp, bottom = 8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Row(
                        modifier = Modifier.weight(1f).clip(RoundedCornerShape(999.dp)).background(PgPanel)
                            .padding(horizontal = 10.dp, vertical = 5.dp),
                    ) {
                        SearchField(
                            value = state.editTitle,
                            onValueChange = { state.editTitle = it },
                            placeholder = "会话名称",
                            modifier = Modifier.weight(1f),
                        )
                    }
                    MiniButton("保存") { state.renameSession(s.id, state.editTitle) }
                }
                Spacer(Modifier.height(4.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    MiniButton(if (s.pinned) "取消置顶" else "置顶") { state.togglePin(s.id) }
                    MiniButton("删除") { state.deleteSession(s.id) }
                }
            }
        }
    }
}

@Composable
internal fun SearchField(
    value: String,
    onValueChange: (String) -> Unit,
    placeholder: String,
    modifier: Modifier = Modifier,
    singleLine: Boolean = true,
) {
    BasicTextField(
        value = value,
        onValueChange = onValueChange,
        singleLine = singleLine,
        textStyle = TextStyle(color = PgText, fontSize = 12.5.sp),
        cursorBrush = SolidColor(PgAccent),
        modifier = modifier,
        decorationBox = { inner ->
            Box(contentAlignment = Alignment.CenterStart) {
                if (value.isEmpty()) Text(placeholder, color = PgMute, fontSize = 12.5.sp)
                inner()
            }
        },
    )
}

@Composable
internal fun MiniButton(text: String, onClick: () -> Unit) {
    Box(
        Modifier.clip(RoundedCornerShape(999.dp)).background(PgCard3).clickable { onClick() }
            .padding(horizontal = 10.dp, vertical = 5.dp),
    ) {
        Text(text, color = PgText, fontSize = 11.sp)
    }
}

// ---------------------------------------------------------------------------- 历史会话浮层

@Composable
private fun SessionsOverlay(state: LinrenHomeState) {
    Box(Modifier.fillMaxSize()) {
        Box(Modifier.fillMaxSize().background(Color(0xB8000000)).clickable { state.sessionsOpen = false })
        Column(
            Modifier.align(Alignment.BottomCenter).fillMaxWidth()
                .padding(horizontal = 14.dp, vertical = 84.dp)
                .heightIn(max = 520.dp)
                .clip(RoundedCornerShape(22.dp)).background(PgPanel)
                .padding(12.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("历史会话", color = PgText, fontSize = 12.5.sp, fontWeight = FontWeight.Medium)
                Spacer(Modifier.weight(1f))
                MiniButton("新建") { state.newSession() }
                Spacer(Modifier.width(6.dp))
                MiniButton("×") { state.sessionsOpen = false }
            }
            Spacer(Modifier.height(8.dp))
            Row(
                modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(999.dp)).background(Color(0xFF141517))
                    .padding(horizontal = 12.dp, vertical = 7.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                SearchField(
                    value = state.sessionQuery,
                    onValueChange = { state.sessionQuery = it },
                    placeholder = "搜索会话...",
                    modifier = Modifier.weight(1f),
                )
            }
            Spacer(Modifier.height(8.dp))
            val list = state.sortedSessions(state.sessionQuery)
            LazyColumn(Modifier.weight(1f, fill = false), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                items(list, key = { it.id }) { s -> SessionRow(state, s) }
            }
            Text("共 ${list.size} 个会话", color = PgMute, fontSize = 10.sp, modifier = Modifier.padding(top = 4.dp))
        }
    }
}

// ---------------------------------------------------------------------------- AI 与模型配置（原生）

@Composable
private fun AiConfigOverlay(state: LinrenHomeState) {
    val scope = rememberCoroutineScope()
    var baseUrl by remember { mutableStateOf(state.config.baseUrl) }
    var apiKey by remember { mutableStateOf(state.config.apiKey) }
    var model by remember { mutableStateOf(state.config.model) }
    var prompt by remember { mutableStateOf(state.config.prompt) }
    var models by remember { mutableStateOf(state.config.models) }
    var busy by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf("") }
    var showKey by remember { mutableStateOf(false) }

    Surface(Modifier.fillMaxSize(), color = PgBg) {
        Column(Modifier.fillMaxSize().background(PgBg).imePadding()) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    Modifier.size(40.dp).clip(CircleShape).background(PgCard2)
                        .clickable { state.configOpen = false },
                    contentAlignment = Alignment.Center,
                ) { Text("←", color = PgText, fontSize = 17.sp) }
                Spacer(Modifier.weight(1f))
                Text("AI 与模型配置", color = PgText, fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
                Spacer(Modifier.weight(1f))
                Spacer(Modifier.size(40.dp))
            }
            Column(
                Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp, vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                CfgLabel("Base URL（填到 /v1）")
                CfgField(baseUrl, { baseUrl = it }, mono = true)
                CfgLabel("API Key")
                Row(verticalAlignment = Alignment.CenterVertically) {
                    CfgField(
                        value = apiKey,
                        onValueChange = { apiKey = it },
                        mono = true,
                        password = !showKey,
                        modifier = Modifier.weight(1f),
                    )
                    Spacer(Modifier.width(8.dp))
                    MiniButton(if (showKey) "隐藏" else "显示") { showKey = !showKey }
                }
                CfgLabel("模型 ID")
                CfgField(model, { model = it }, mono = true)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        onClick = {
                            if (busy) return@Button
                            busy = true
                            notice = "正在拉取模型列表…"
                            scope.launch {
                                runCatching { LinrenHttp.fetchModels(state.buildCfg(), baseUrl, apiKey) }
                                    .onSuccess { list ->
                                        if (list.isEmpty()) {
                                            notice = "上游未返回模型 ID，请检查 Base URL 与 Key"
                                        } else {
                                            models = list
                                            notice = "已获取 ${list.size} 个模型，点击下方选择"
                                        }
                                    }
                                    .onFailure { notice = "拉取失败：${it.message}" }
                                busy = false
                            }
                        },
                        enabled = !busy,
                        shape = RoundedCornerShape(999.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = PgCard3, contentColor = Color.White),
                    ) { Text("拉取模型", fontSize = 12.5.sp) }
                    Button(
                        onClick = {
                            if (busy) return@Button
                            busy = true
                            notice = "正在测试连接…"
                            scope.launch {
                                val t0 = System.currentTimeMillis()
                                runCatching { LinrenHttp.fetchModels(state.buildCfg(), baseUrl, apiKey) }
                                    .onSuccess { list ->
                                        val ms = System.currentTimeMillis() - t0
                                        notice = "连接正常：$baseUrl · 延迟 ${ms}ms · 可用模型 ${list.size} 个"
                                    }
                                    .onFailure { notice = "连接失败：${it.message}" }
                                busy = false
                            }
                        },
                        enabled = !busy,
                        shape = RoundedCornerShape(999.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = PgCard3, contentColor = Color.White),
                    ) { Text("测试连接", fontSize = 12.5.sp) }
                }
                if (notice.isNotBlank()) {
                    Text(notice, color = Color(0xFF93C5FD), fontSize = 11.5.sp)
                }
                if (models.isNotEmpty()) {
                    CfgLabel("可用模型（点击选择）")
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        models.forEach { id ->
                            val picked = id == model
                            Row(
                                modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp))
                                    .background(if (picked) Color(0xFF152033) else PgCard)
                                    .clickable { model = id }
                                    .padding(horizontal = 12.dp, vertical = 8.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    id,
                                    color = if (picked) Color(0xFFCFE3FF) else PgText,
                                    fontSize = 12.sp,
                                    fontFamily = FontFamily.Monospace,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f),
                                )
                                if (picked) Text("✓", color = Color(0xFF93C5FD), fontSize = 12.sp)
                            }
                        }
                    }
                }
                CfgLabel("任务提示词（可选）")
                CfgField(prompt, { prompt = it }, mono = false, singleLine = false)
                Spacer(Modifier.height(4.dp))
                Button(
                    onClick = {
                        state.applyConfig(baseUrl, apiKey, model, models, prompt)
                        state.toast("配置已保存")
                        state.configOpen = false
                    },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(999.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = PgAccent, contentColor = Color.White),
                ) { Text("保存", fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold) }
                Text(
                    "配置保存在原生存储里，不再依赖 WebView 的 localStorage；下次发送消息即生效。",
                    color = PgMute,
                    fontSize = 11.sp,
                )
                Spacer(Modifier.height(24.dp))
            }
        }
    }
}

@Composable
private fun CfgLabel(text: String) {
    Text(text, color = PgDim, fontSize = 11.5.sp)
}

@Composable
private fun CfgField(
    value: String,
    onValueChange: (String) -> Unit,
    mono: Boolean = false,
    password: Boolean = false,
    singleLine: Boolean = true,
    modifier: Modifier = Modifier,
) {
    Box(
        modifier = modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(PgCard)
            .padding(horizontal = 12.dp, vertical = 10.dp),
    ) {
        BasicTextField(
            value = value,
            onValueChange = onValueChange,
            singleLine = singleLine,
            textStyle = TextStyle(
                color = PgText,
                fontSize = 12.5.sp,
                fontFamily = if (mono) FontFamily.Monospace else FontFamily.Default,
            ),
            cursorBrush = SolidColor(PgAccent),
            visualTransformation = if (password) PasswordVisualTransformation() else VisualTransformation.None,
            modifier = Modifier.fillMaxWidth().heightIn(min = 18.dp),
            decorationBox = { inner ->
                Box(contentAlignment = Alignment.CenterStart) {
                    if (value.isEmpty()) Text("留空", color = PgMute, fontSize = 12.5.sp)
                    inner()
                }
            },
        )
    }
}

// ---------------------------------------------------------------------------- 命令输出面板

@Composable
private fun CmdPanel(state: LinrenHomeState) {
    val listState = rememberLazyListState()
    LaunchedEffect(state.cmdLines.size) {
        if (state.cmdLines.isNotEmpty()) {
            runCatching { listState.scrollToItem(state.cmdLines.lastIndex) }
        }
    }
    Box(Modifier.fillMaxSize().background(PgBg)) {
        Column(Modifier.fillMaxSize()) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 9.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("termux://husk-guest", color = PgText, fontSize = 11.5.sp, fontFamily = FontFamily.Monospace)
                Spacer(Modifier.width(6.dp))
                Dot(if (state.cmdRunning) PgBlue else PgGray, size = 6)
                Spacer(Modifier.width(6.dp))
                Text(
                    if (state.mode == HomeMode.AI) "只读观察 · 原生命令输出" else "指令模式 · 可执行命令",
                    color = PgMute,
                    fontSize = 10.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                MiniButton("返回 ×") { state.cmdOpen = false }
            }
            Box(Modifier.fillMaxWidth().height(1.dp).background(PgLine))
            LazyColumn(
                state = listState,
                modifier = Modifier.weight(1f).fillMaxWidth(),
                contentPadding = PaddingValues(horizontal = 14.dp, vertical = 10.dp),
            ) {
                if (state.cmdLines.isEmpty()) {
                    item {
                        Text(if (state.mode == HomeMode.AI) "（暂无命令输出：AI 执行命令时会实时显示在这里）" else "（暂无命令输出：输入命令或点快捷指令执行）", color = PgMute, fontSize = 11.5.sp)
                    }
                }
                items(state.cmdLines) { line ->
                    Text(
                        line.text.ifEmpty { " " },
                        color = when (line.kind) {
                            "cmd" -> PgText
                            "err" -> PgRed
                            "dim" -> PgMute
                            else -> Color(0xFFD4D4D8)
                        },
                        fontSize = 12.sp,
                        lineHeight = 19.sp,
                        fontFamily = FontFamily.Monospace,
                    )
                }
            }
        }
        Box(
            Modifier.align(Alignment.BottomEnd).padding(16.dp)
                .clip(RoundedCornerShape(999.dp)).background(PgCard2)
                .clickable {
                    val text = state.cmdLines.joinToString("\n") { it.text }
                    if (text.isBlank()) state.toast("暂无可复制的输出") else state.copyText(text, "已复制命令输出")
                }
                .padding(horizontal = 14.dp, vertical = 7.dp),
        ) {
            Text("复制", color = PgText, fontSize = 11.5.sp, fontWeight = FontWeight.Medium)
        }
    }
}

// ---------------------------------------------------------------------------- 思考过程浮层

@Composable
private fun ThinkingOverlay(text: String, onClose: () -> Unit) {
    Box(Modifier.fillMaxSize()) {
        Box(Modifier.fillMaxSize().background(Color(0xB8000000)).clickable { onClose() })
        Column(
            Modifier.align(Alignment.BottomCenter).fillMaxWidth().heightIn(max = 500.dp)
                .clip(RoundedCornerShape(topStart = 22.dp, topEnd = 22.dp))
                .background(PgPanel).padding(16.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("思考过程", color = PgText, fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold)
                Spacer(Modifier.weight(1f))
                MiniButton("×") { onClose() }
            }
            Spacer(Modifier.height(10.dp))
            Column(Modifier.verticalScroll(rememberScrollState())) {
                Text(
                    text.ifBlank { "（暂无内容）" },
                    color = Color(0xFFD4D4D8),
                    fontSize = 12.5.sp,
                    lineHeight = 19.sp,
                )
            }
        }
    }
}

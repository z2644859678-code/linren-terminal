package com.linren.terminal

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.Uri
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.addCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.platform.ComposeView
import java.io.File
import java.io.RandomAccessFile
import java.util.concurrent.Executors
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/**
 * 独立中文 AI 终端入口：前台服务拉起本机 guest 后，原生 Compose 主屏接管全部界面。
 * 三期已移除内嵌 WebView 浮层与 H5 资产：设置页、插件管理、工作区浏览全部为原生页面。
 */
class MainActivity : ComponentActivity() {
    companion object {
        private const val TAG = "LinRenMain"
        private const val DEFAULT_PORT = 8765
        private const val EXPORT_REQ = 4302
        private const val PLUGIN_MAX_BYTES = 100L * 1024 * 1024
    }

    internal fun currentPort(): Int = try {
        val f = File(filesDir, "linren/port")
        if (f.exists()) f.readText().trim().toIntOrNull() ?: DEFAULT_PORT else DEFAULT_PORT
    } catch (_: Exception) {
        DEFAULT_PORT
    }

    // agentAlive() 是阻塞式 HTTP 探测，必须在后台线程调用（主线程会触发 NetworkOnMainThreadException 并被吞成 false）
    private val ioExecutor = Executors.newSingleThreadExecutor()
    private fun probeAlive(onResult: (Boolean) -> Unit) {
        ioExecutor.execute {
            val alive = try {
                BootstrapService.agentAlive(currentPort())
            } catch (_: Exception) {
                false
            }
            handler.post { onResult(alive) }
        }
    }

    // 原生主屏的文件选择回调：target = attach（附加到对话）/ workspace（导入工作区）/ plugin（导入插件包）
    internal var onFilesPicked: ((String, List<PendingAttachment>) -> Unit)? = null
    private var pendingPickTarget: String? = null

    private val attachDir: File
        get() = File(cacheDir, "attach").apply { if (!isDirectory) mkdirs() }

    // 系统文件选择器：结果在后台复制为应用缓存文件，脱离 content:// 临时授权，再回调原生主屏
    private val filePicker = registerForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        val target = pendingPickTarget ?: return@registerForActivityResult
        pendingPickTarget = null
        if (uris.isNullOrEmpty()) return@registerForActivityResult
        ioExecutor.execute {
            val maxBytes = if (target == "plugin") PLUGIN_MAX_BYTES else LinrenUpload.MAX_BYTES
            val out = ArrayList<PendingAttachment>()
            uris.forEach { uri ->
                try {
                    val name = LinrenUpload.safeName(displayName(uri))
                    val dst = File(attachDir, LinrenUpload.newId() + "_" + name)
                    val copied = contentResolver.openInputStream(uri)?.use { ins ->
                        dst.outputStream().use { o -> ins.copyTo(o) }
                    } ?: 0L
                    if (copied <= 0L || dst.length() > maxBytes) {
                        runCatching { dst.delete() }
                    } else {
                        out.add(PendingAttachment(LinrenUpload.newId(), name, dst.length(), dst))
                    }
                } catch (_: Exception) {
                }
            }
            handler.post { onFilesPicked?.invoke(target, out) }
        }
    }

    /** 打开系统文件选择器并返回复制好的本地文件（target 区分「附加」「导入工作区」「导入插件」）。 */
    internal fun pickFiles(target: String) {
        runOnUiThread {
            try {
                pendingPickTarget = target
                filePicker.launch(arrayOf("*/*"))
            } catch (e: Exception) {
                pendingPickTarget = null
                Toast.makeText(this, "无法打开文件选择器：${e.message}", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun displayName(uri: Uri): String {
        try {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (idx >= 0) {
                        val v = c.getString(idx)
                        if (!v.isNullOrBlank()) return v
                    }
                }
            }
        } catch (_: Exception) {
        }
        return uri.lastPathSegment?.substringAfterLast('/') ?: "file"
    }

    private lateinit var overlay: LinearLayout
    private lateinit var root: FrameLayout
    // 主屏为 Compose 原生界面；agent 就绪后置 true 才组合 Home
    private val agentReady = mutableStateOf(false)
    private lateinit var statusText: TextView
    private lateinit var logText: TextView
    private lateinit var logScroll: ScrollView
    // G：原生首启进度组件（转圈 + 12 段块状进度 + 百分比；-1 时切换为不确定流动条）
    private lateinit var progressBox: LinearLayout
    private lateinit var nativeSpinner: ProgressBar
    private lateinit var nativeBlocks: LinearLayout
    private lateinit var nativeIndeterminate: ProgressBar
    private lateinit var progressPct: TextView
    private val progressBlockViews = ArrayList<View>()
    private var ready = false
    private var lastBackAt = 0L
    // 日志增量刷新：已读字节偏移、文件 mtime、用户是否手动上翻
    private var logOffset = 0L
    private var lastLogMtime = 0L
    private var userScrolledUp = false
    // 保存工作区文件到手机：SAF ACTION_CREATE_DOCUMENT 的待导出 guest 文件与原生完成回调
    private var pendingExport: File? = null
    private var pendingExportCb: ((Boolean, String) -> Unit)? = null
    private val handler = android.os.Handler(android.os.Looper.getMainLooper())
    // 首启安装可能持续数分钟，遮罩期间每秒刷新一次日志，用户能直接看到进度
    private val logTicker = object : Runnable {
        override fun run() {
            if (overlay.visibility == View.VISIBLE) refreshLog()
            handler.postDelayed(this, 1000)
        }
    }

    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val ok = intent.getBooleanExtra(BootstrapService.EXTRA_READY, false)
            val msg = intent.getStringExtra(BootstrapService.EXTRA_MESSAGE) ?: ""
            val hasProgress = intent.hasExtra(BootstrapService.EXTRA_PROGRESS)
            val progress = intent.getIntExtra(BootstrapService.EXTRA_PROGRESS, 0)
            val progressLabel = intent.getStringExtra(BootstrapService.EXTRA_PROGRESS_LABEL) ?: ""
            runOnUiThread {
                // 进度广播不带 EXTRA_MESSAGE，避免空串覆盖状态文案
                if (msg.isNotEmpty()) statusText.text = msg
                if (hasProgress) updateNativeProgress(progress, progressLabel)
                refreshLog()
                // 就绪广播必须能放行遮罩，避免初始化完成后仍盖住主屏
                if (ok) markReady() else if (!agentReady.value) showOverlay()
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        LinrenKeepAlive.init(this)
        // 不启用 edge-to-edge：保持系统默认 fitsSystemWindows，内容区天然位于状态栏与三键导航栏之上
        // 上次运行的待发送附件缓存属于临时副本，启动时清空（附件栏状态不跨进程保留）
        runCatching { File(cacheDir, "attach").deleteRecursively() }

        statusText = TextView(this).apply {
            text = "正在初始化本地 Ubuntu 24.04 终端…"
            textSize = 15f
            setTextColor(Color.parseColor("#E8EDF2"))
        }
        logText = TextView(this).apply {
            textSize = 11f
            setTextColor(Color.parseColor("#93A0AE"))
            typeface = android.graphics.Typeface.MONOSPACE
            setTextIsSelectable(true)
            setLineSpacing(0f, 1.15f)
        }
        logScroll = ScrollView(this).apply {
            addView(logText, ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
            ))
            setPadding(0, 16, 0, 0)
            // 日志区占满剩余高度，并且默认滚到底部——失败原因永远在最后几行
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f
            )
            // 用户手动上翻查看历史时，不被新日志强制拽回底部；回到底部后恢复自动滚底
            setOnTouchListener { _, e ->
                if (e.action == android.view.MotionEvent.ACTION_UP ||
                    e.action == android.view.MotionEvent.ACTION_CANCEL
                ) {
                    userScrolledUp = scrollY < logText.height - height - 20
                }
                false
            }
            // append() 后 TextView 高度要等下一次 layout 才更新。布局完成时再精确贴底一次，
            // 保证最后一行可见。增量 append 不会像整段 setText 那样把位置先重置到顶部，
            // 这里只做"贴底"，从机制上消除 顶->底 循环跳动。
            logText.addOnLayoutChangeListener { _, _, _, _, bottom, _, _, _, oldBottom ->
                if (!userScrolledUp && bottom != oldBottom) {
                    scrollTo(0, bottom)
                }
            }
        }
        val copyBtn = Button(this).apply {
            text = "复制日志"
            setOnClickListener { copyLog() }
        }
        val retry = Button(this).apply {
            text = "重新连接"
            setOnClickListener {
                BootstrapService.start(this@MainActivity)
                statusText.text = "正在重新初始化，请稍候…"
                showOverlay()
                handler.postDelayed({
                    probeAlive { alive ->
                        if (alive) markReady()
                        else statusText.text = "本地后端尚未就绪，正在继续初始化，请稍候…"
                    }
                }, 1200)
            }
        }
        val btnRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            setPadding(0, 20, 0, 0)
            addView(copyBtn)
            addView(retry, LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { leftMargin = 24 })
        }
        // G：首启进度区——中间转圈 + 12 段块状进度条 + 百分比（无精确阶段时切换不确定流动条）
        val density = resources.displayMetrics.density
        fun dp(v: Int): Int = (v * density).toInt()
        nativeSpinner = ProgressBar(this, null, android.R.attr.progressBarStyleSmall).apply {
            layoutParams = LinearLayout.LayoutParams(dp(26), dp(26)).apply { bottomMargin = dp(8) }
        }
        progressPct = TextView(this).apply {
            text = "0%"
            textSize = 14f
            setTextColor(Color.parseColor("#FFFFFF"))
            gravity = Gravity.CENTER
            setPadding(0, dp(2), 0, dp(8))
        }
        nativeBlocks = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
            )
            val blockCount = 12
            for (i in 0 until blockCount) {
                val b = View(this@MainActivity).apply {
                    setBackgroundColor(Color.parseColor("#2B2C2F"))
                    layoutParams = LinearLayout.LayoutParams(0, dp(12), 1f).apply {
                        marginStart = dp(2); marginEnd = dp(2)
                    }
                }
                progressBlockViews.add(b)
                addView(b)
            }
        }
        nativeIndeterminate = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
            isIndeterminate = true
            visibility = View.GONE
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(10)
            )
        }
        progressBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(0, dp(18), 0, dp(4))
            visibility = View.GONE
            addView(nativeSpinner)
            addView(progressPct)
            addView(nativeBlocks)
            addView(nativeIndeterminate)
        }
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(32, 40, 32, 28)
            addView(statusText)
            addView(progressBox)
            addView(logScroll)
            addView(btnRow)
        }
        overlay = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#11151B"))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
            )
            addView(box, LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
            ))
        }

        // 注意：FrameLayout 内有同名属性 overlay(ViewGroupOverlay)，这里先取出局部变量
        val overlayView = overlay
        // 原生主屏（Compose）：agent 就绪后组合；三期已移除 WebView，全部页面均为原生 Compose
        val composeView = ComposeView(this).apply {
            setBackgroundColor(Color.BLACK)
            setContent {
                if (agentReady.value) LinrenHomeRoot(this@MainActivity)
            }
        }
        root = FrameLayout(this).apply {
            setBackgroundColor(Color.BLACK)
            addView(composeView, FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
            ))
            addView(overlayView, FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
            ))
        }
        // 遮罩初始隐藏，只有后端未就绪时才显示，避免进入界面先闪一下初始化内容
        overlayView.visibility = View.GONE
        setContentView(root)

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                // 原生浮层的逐级返回由 Compose BackHandler 处理；未命中时这里做双击退出
                val now = System.currentTimeMillis()
                if (now - lastBackAt < 2000) {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                } else {
                    lastBackAt = now
                    Toast.makeText(this@MainActivity, "再按一次退出 LinRen 终端", Toast.LENGTH_SHORT).show()
                }
            }
        })

        val filter = IntentFilter(BootstrapService.ACTION_STATE)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(receiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(receiver, filter)
        }

        BootstrapService.start(this)
        refreshLog()
        handler.postDelayed(logTicker, 1000)
        // 阻塞探测放后台线程：主线程直接调 agentAlive 会被 NetworkOnMainThreadException 吞成 false
        probeAlive { alive -> if (alive) markReady() else showOverlay() }
    }

    /** agent 就绪：放行初始化遮罩并组合原生主屏。 */
    private fun markReady() {
        ready = true
        if (!agentReady.value) agentReady.value = true
        hideOverlay()
    }

    /** 本机 agent 的访问令牌。 */
    internal fun localToken(): String {
        val tokenFile = File(filesDir, "root/etc/husk/linren-token")
        return if (tokenFile.isFile) tokenFile.readText().trim() else ""
    }

    override fun onResume() {
        super.onResume()
        // 原生主屏常驻，只需在尚未就绪时重新探测一次后端
        if (!agentReady.value) {
            probeAlive { alive -> if (alive) markReady() else showOverlay() }
        }
    }

    private fun showOverlay() {
        runOnUiThread { overlay.visibility = View.VISIBLE }
    }

    private fun hideOverlay() {
        runOnUiThread {
            overlay.visibility = View.GONE
            if (::progressBox.isInitialized) progressBox.visibility = View.GONE
        }
    }

    /** G：更新原生块状进度。progress 0-100 点亮对应块；-1 为不确定态（流动条 + 省略号）。 */
    private fun updateNativeProgress(progress: Int, label: String?) {
        if (!::progressBox.isInitialized) return
        progressBox.visibility = View.VISIBLE
        if (!label.isNullOrBlank()) statusText.text = label
        if (progress < 0) {
            nativeBlocks.visibility = View.GONE
            nativeIndeterminate.visibility = View.VISIBLE
            progressPct.text = "…"
            return
        }
        val p = progress.coerceIn(0, 100)
        nativeIndeterminate.visibility = View.GONE
        nativeBlocks.visibility = View.VISIBLE
        progressPct.text = "$p%"
        val lit = Math.round(p / 100f * progressBlockViews.size)
        for (i in progressBlockViews.indices) {
            progressBlockViews[i].setBackgroundColor(
                Color.parseColor(if (i < lit) "#3B82F6" else "#2B2C2F")
            )
        }
    }

    /**
     * 增量读取启动日志：只追加上次偏移之后的新内容，不整段替换 TextView。
     * 整段 text= 替换会触发每帧重排 + 高度回缩，配合异步 fullScroll 造成"先到顶再到底"的跳动；
     * 这里改为尾部 append、同步 scrollTo，并在文件被截断/重写时自动复位偏移量。
     */
    private fun refreshLog() {
        try {
            val log = File(filesDir, "linren/first-boot.log")
            if (!log.exists()) {
                runOnUiThread { if (logText.text.isEmpty()) logText.setText("尚无启动日志") }
                return
            }
            // mtime 未变：内容没有新增，直接跳过，不重读不重绘
            val mtime = log.lastModified()
            if (mtime == lastLogMtime && logOffset > 0) return

            // 文件长度小于已读偏移：说明日志被截断/重写（脚本重试另存 .prev 后新建），偏移复位
            if (log.length() < logOffset) {
                logOffset = 0L
                runOnUiThread { logText.setText("") }
            }

            val raf = RandomAccessFile(log, "r")
            val chunk = raf.use { r ->
                r.seek(logOffset)
                val buf = ByteArray(8192)
                val sb = StringBuilder()
                var n = 0
                while (r.read(buf).also { n = it } > 0) {
                    sb.append(String(buf, 0, n))
                }
                logOffset = r.length()
                sb.toString()
            }
            lastLogMtime = mtime
            if (chunk.isEmpty()) return

            runOnUiThread {
                logText.append(chunk)
                // 用户没上翻才自动滚底；同步定位，不 post 到下一帧
                if (!userScrolledUp) {
                    logScroll.scrollTo(0, logText.height)
                }
            }
        } catch (_: Exception) {
        }
    }

    private fun copyLog() {
        try {
            val text = try {
                val log = File(filesDir, "linren/first-boot.log")
                if (log.exists()) log.readText().takeLast(12000) else ""
            } catch (_: Exception) { "" }
            if (text.isNotEmpty()) {
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
                cm.setPrimaryClip(android.content.ClipData.newPlainText("linren-log", text))
                statusText.text = "启动日志已复制到剪贴板"
            } else {
                statusText.text = "暂无启动日志可复制"
            }
        } catch (_: Exception) {
        }
    }

    /** 设置页「重置环境」：终端侧重置（仅清临时区），完成后进程重启。仅设置页可触发。 */
    internal fun requestManualReset() {
        Toast.makeText(this, "正在重置运行环境…", Toast.LENGTH_SHORT).show()
        Thread {
            try {
                ManualResetHelper.performReset(this)
            } catch (e: Exception) {
                Log.w(TAG, "manual reset failed", e)
            }
            runOnUiThread { ManualResetHelper.restartApp(this) }
        }.start()
    }

    /** 导出工作区文件到手机（SAF 保存位置），完成时回调原生 toast 文案。 */
    internal fun exportFileToPhone(rel: String, sessionId: String, cb: (Boolean, String) -> Unit) {
        pendingExportCb = cb
        val res = beginExport(rel, "work", sessionId)
        val o = runCatching { org.json.JSONObject(res) }.getOrNull()
        if (o == null || !o.optBoolean("ok")) {
            pendingExportCb = null
            pendingExport = null
            cb(false, o?.optString("error")?.ifBlank { "导出失败" } ?: "导出失败")
        }
    }

    /** 导出当前会话工作区为 ZIP 到手机（后台打包 → SAF 保存位置）。 */
    internal fun exportWorkspaceZip(sessionId: String, cb: (Boolean, String) -> Unit) {
        pendingExportCb = cb
        val res = beginWorkspaceZipExport("work", sessionId)
        val o = runCatching { org.json.JSONObject(res) }.getOrNull()
        if (o == null || !o.optBoolean("ok")) {
            pendingExportCb = null
            pendingExport = null
            cb(false, o?.optString("error")?.ifBlank { "导出失败" } ?: "导出失败")
        }
    }

    /** 把 guest 内工作区文件通过系统文件选择器写到用户选择的手机位置。 */
    private fun beginExport(rel: String, dest: String, sessionId: String): String {
        val safe = rel.trim().trimStart('/').replace('\\', '/')
        if (safe.isEmpty() || safe.contains("..") || safe.contains("//")) {
            return exportResult(false, safe, 0, "路径非法")
        }
        val sub = when (dest) {
            "work", "inbox", "preview" -> dest
            else -> return exportResult(false, safe, 0, "未知目标目录")
        }
        val sid = sessionId.replace(Regex("[^A-Za-z0-9_.-]"), "").take(64)
        val guestDirs = if (sid.isNotEmpty() && sid != "default")
            listOf("root/root/.linren/sessions/$sid/$sub",
                   "root/root/.linren/$sub/sessions/$sid/$sub")
        else listOf("root/root/.linren/$sub")
        val file = guestDirs.map { File(filesDir, "$it/$safe") }.firstOrNull { it.isFile }
            ?: File(filesDir, "${guestDirs.last()}/$safe")
        if (!file.isFile) return exportResult(false, file.name, 0, "文件不存在或不是普通文件")
        if (file.length() > 80L * 1024 * 1024) return exportResult(false, file.name, file.length(), "文件过大")
        pendingExport = file
        runOnUiThread {
            try {
                val intent = Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "*/*"
                    putExtra(Intent.EXTRA_TITLE, file.name)
                }
                @Suppress("DEPRECATION")
                startActivityForResult(intent, EXPORT_REQ)
            } catch (e: Exception) {
                pendingExport = null
                notifyExport(false, file.name, 0, "无法打开系统文件选择器：${e.message}")
            }
        }
        return exportResult(true, file.name, file.length(), "").let {
            org.json.JSONObject(it).apply { put("pending", true) }.toString()
        }
    }

    /** v1.0.33：工作区 ZIP 导出（后台打包 → 系统保存位置）。与 /api/workspace/export 同语义。 */
    private fun beginWorkspaceZipExport(dest: String, sessionId: String): String {
        val sub = when (dest) {
            "work", "inbox" -> dest
            else -> return exportResult(false, "workspace.zip", 0, "未知目标目录")
        }
        val sid = sessionId.replace(Regex("[^A-Za-z0-9_.-]"), "").take(64)
        val guestDirs = if (sid.isNotEmpty() && sid != "default")
            listOf("root/root/.linren/sessions/$sid/$sub",
                   "root/root/.linren/$sub/sessions/$sid/$sub")
        else listOf("root/root/.linren/$sub")
        val root = guestDirs.map { File(filesDir, it) }.firstOrNull { it.isDirectory }
            ?: File(filesDir, guestDirs.first())
        val tmp = File(cacheDir, "workspace.zip")
        ioExecutor.execute {
            var ok = false
            var err = ""
            try {
                if (tmp.exists()) tmp.delete()
                ZipOutputStream(tmp.outputStream().buffered()).use { zos ->
                    if (root.isDirectory) {
                        var count = 0
                        root.walkTopDown().forEach { f ->
                            if (!f.isFile || java.nio.file.Files.isSymbolicLink(f.toPath()) || count >= 500) return@forEach
                            val rel = f.relativeTo(root).path.replace(File.separatorChar, '/')
                            if (rel.split('/').any { it.startsWith(".") }) return@forEach
                            zos.putNextEntry(ZipEntry(rel))
                            f.inputStream().use { it.copyTo(zos) }
                            zos.closeEntry()
                            count++
                        }
                    }
                }
                ok = tmp.isFile
            } catch (e: Exception) {
                err = e.message ?: "打包失败"
            }
            runOnUiThread {
                if (!ok) {
                    notifyExport(false, "workspace.zip", 0, err.ifEmpty { "打包失败" })
                    return@runOnUiThread
                }
                pendingExport = tmp
                try {
                    val intent = Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = "application/zip"
                        putExtra(Intent.EXTRA_TITLE, "workspace.zip")
                    }
                    @Suppress("DEPRECATION")
                    startActivityForResult(intent, EXPORT_REQ)
                } catch (e: Exception) {
                    pendingExport = null
                    notifyExport(false, "workspace.zip", 0, "无法打开系统文件选择器：${e.message}")
                }
            }
        }
        return org.json.JSONObject(exportResult(true, "workspace.zip", 0, "")).apply {
            put("pending", true)
        }.toString()
    }

    private fun exportResult(ok: Boolean, name: String, size: Long, error: String): String =
        org.json.JSONObject().apply {
            put("ok", ok); put("name", name); put("size", size); put("error", error)
        }.toString()

    private fun notifyExport(ok: Boolean, name: String, size: Long, error: String) {
        val cb = pendingExportCb
        pendingExportCb = null
        val msg = if (ok) "已保存到手机：$name" else error.ifBlank { "导出失败" }
        runOnUiThread { cb?.invoke(ok, msg) }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode == EXPORT_REQ) {
            val file = pendingExport
            pendingExport = null
            val uri = if (resultCode == RESULT_OK) data?.data else null
            if (file == null || uri == null) {
                notifyExport(false, file?.name ?: "", 0, "已取消或未选择保存位置")
                return
            }
            ioExecutor.execute {
                val ok = try {
                    contentResolver.openOutputStream(uri)?.use { out ->
                        file.inputStream().use { it.copyTo(out) }
                    } != null
                } catch (e: Exception) {
                    Log.w(TAG, "export to phone failed", e)
                    false
                }
                val exportedSize = file.length()
                if (file.name == "workspace.zip" && file.parentFile == cacheDir) {
                    try { file.delete() } catch (_: Exception) {}
                }
                runOnUiThread {
                    notifyExport(ok, file.name, exportedSize, if (ok) "" else "写入手机存储失败")
                }
            }
            return
        }
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
    }

    override fun onDestroy() {
        handler.removeCallbacks(logTicker)
        onFilesPicked = null
        pendingExportCb = null
        ioExecutor.shutdownNow()
        runCatching { unregisterReceiver(receiver) }
        super.onDestroy()
    }
}

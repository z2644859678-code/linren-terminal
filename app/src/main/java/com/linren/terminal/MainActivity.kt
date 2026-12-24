package com.linren.terminal

import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import java.io.File

/** 独立中文 AI 终端入口：前台服务拉起本机 guest 后，WebView 同源加载 LinRen 前端。 */
class MainActivity : Activity() {
    companion object {
        private const val TAG = "LinRenMain"
        private const val DEFAULT_PORT = 8765
    }

    private fun currentPort(): Int = try {
        val f = File(filesDir, "linren/port")
        if (f.exists()) f.readText().trim().toIntOrNull() ?: DEFAULT_PORT else DEFAULT_PORT
    } catch (_: Exception) {
        DEFAULT_PORT
    }

    // 带版本号：覆盖安装后 URL 一定与旧页面不同，厂商 WebView 的磁盘/BFCache 也不会命中旧前端
    private fun consoleUrl(): String = "http://127.0.0.1:${currentPort()}/?v=${BuildConfig.VERSION_CODE}"

    private lateinit var webView: WebView
    private lateinit var overlay: LinearLayout
    private lateinit var statusText: TextView
    private lateinit var logText: TextView
    private lateinit var logScroll: ScrollView
    private var ready = false
    private var lastLog = ""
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
            runOnUiThread {
                statusText.text = msg
                refreshLog()
                if (ok) loadConsole() else showOverlay()
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        webView = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#11151B"))
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                javaScriptCanOpenWindowsAutomatically = false
                allowFileAccess = false
                allowContentAccess = false
                useWideViewPort = true
                loadWithOverviewMode = false
                mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
                cacheMode = WebSettings.LOAD_NO_CACHE
            }
            webViewClient = object : WebViewClient() {
                override fun onReceivedError(
                    view: WebView?, request: WebResourceRequest?, error: WebResourceError?
                ) {
                    if (request?.url?.host == "127.0.0.1") {
                        ready = false
                        statusText.text = "本地后端暂不可用：${error?.description ?: "请等待初始化完成"}"
                        refreshLog()
                        showOverlay()
                    }
                }

                override fun onPageFinished(view: WebView?, url: String?) {
                    if (url != null && url.startsWith(consoleUrl())) {
                        ready = true
                        hideOverlay()
                    }
                }
            }
        }

        webView.clearCache(true)
        Log.i(TAG, "LinRen ${BuildConfig.VERSION_NAME}(${BuildConfig.VERSION_CODE}) WebView cache disabled")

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
                handler.postDelayed({ if (BootstrapService.agentAlive(currentPort())) loadConsole() }, 1200)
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
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(32, 40, 32, 28)
            addView(statusText)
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

        setContentView(webView, ViewGroup.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        ))
        addContentView(overlay, ViewGroup.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        ))

        val filter = IntentFilter(BootstrapService.ACTION_STATE)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(receiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(receiver, filter)
        }

        BootstrapService.start(this)
        refreshLog()
        handler.postDelayed(logTicker, 1000)
        if (BootstrapService.agentAlive(currentPort())) loadConsole() else showOverlay()
    }

    private fun loadConsole() {
        runOnUiThread {
            val url = consoleUrl()
            Log.i(TAG, "loadConsole ${BuildConfig.VERSION_NAME}(${BuildConfig.VERSION_CODE}) -> $url")
            try {
                val tokenFile = File(filesDir, "root/etc/husk/linren-token")
                val token = if (tokenFile.isFile) tokenFile.readText().trim() else ""
                if (token.isNotEmpty()) {
                    webView.loadUrl(url, mapOf("X-Linren-Token" to token))
                } else {
                    webView.loadUrl(url)
                }
            } catch (e: Exception) {
                Log.e(TAG, "loadUrl", e)
            }
        }
    }

    override fun onResume() {
        super.onResume()
        // 切回前台时强制重载，避免恢复任务栈后仍显示覆盖安装前的旧 DOM
        if (BootstrapService.agentAlive(currentPort())) loadConsole()
    }

    private fun showOverlay() {
        runOnUiThread { overlay.visibility = View.VISIBLE }
    }

    private fun hideOverlay() {
        runOnUiThread { overlay.visibility = View.GONE }
    }

    private fun refreshLog() {
        try {
            val log = File(filesDir, "linren/first-boot.log")
            val text = if (log.exists()) {
                val full = log.readText()
                // 失败原因永远在末尾：只取最后若干行，保证一屏能直接看到
                val lines = full.split("\n")
                lines.takeLast(120).joinToString("\n").takeLast(12000)
            } else "尚无启动日志"
            lastLog = text
            runOnUiThread {
                logText.text = text
                logScroll.post { logScroll.fullScroll(View.FOCUS_DOWN) }
            }
        } catch (_: Exception) {
        }
    }

    private fun copyLog() {
        try {
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
            cm.setPrimaryClip(android.content.ClipData.newPlainText("linren-log", lastLog))
            statusText.text = "启动日志已复制到剪贴板"
        } catch (_: Exception) {
        }
    }

    override fun onBackPressed() {
        if (!ready || !webView.canGoBack()) super.onBackPressed() else webView.goBack()
    }

    override fun onDestroy() {
        handler.removeCallbacks(logTicker)
        unregisterReceiver(receiver)
        webView.destroy()
        super.onDestroy()
    }
}

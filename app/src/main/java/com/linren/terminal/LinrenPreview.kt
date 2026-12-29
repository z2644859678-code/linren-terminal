package com.linren.terminal

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Rect
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.view.PixelCopy
import android.view.View
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.CookieManager
import android.webkit.WebSettings
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import android.webkit.WebViewDatabase
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import kotlinx.coroutines.delay
import org.json.JSONArray
import org.json.JSONObject

/**
 * 预览目标：preview 根目录下的一个预览目录（html-YYYYMMDD-HHMMSS / combo-…）+ 入口文件。
 * [url] 是拼好的本机 agent 静态预览地址：<origin>/api/preview/<dir>/<file>。
 */
/** 清理预览 WebView 的 IndexedDB/localStorage/Cookie/缓存：预览数据不跨会话残留，删除会话时也调用。 */
internal fun clearPreviewWebData(context: Context, web: WebView? = null) {
    runCatching { web?.stopLoading() }
    runCatching { web?.clearCache(true) }
    runCatching { web?.clearHistory() }
    runCatching { web?.clearFormData() }
    runCatching { WebStorage.getInstance().deleteAllData() }
    runCatching { WebViewDatabase.getInstance(context).clearFormData() }
    runCatching { WebViewDatabase.getInstance(context).clearHttpAuthUsernamePassword() }
    runCatching {
        CookieManager.getInstance().removeAllCookies(null)
        CookieManager.getInstance().flush()
    }
}

internal data class PreviewTarget(
    val dir: String,
    val file: String,
    val title: String,
    val url: String,
    val cfg: LinrenConfig,
    /** 预览准备阶段发现的问题（如缺少相对资源），直接显示在预览页顶部，不再静默白屏。 */
    val warnings: List<String> = emptyList(),
)

/**
 * 预览页与 LinRen 宿主之间的权限桥（一头接安卓运行时权限，一头接导入的 ZIP/HTML 页面）。
 *
 * 页面里用 window.LinRenHost：
 *   LinRenHost.permissions()            -> ["camera","microphone","location","notifications","clipboard"]
 *   LinRenHost.status("camera")         -> {"name":"camera","status":"granted|prompt|unsupported"}
 *   LinRenHost.request("camera", "cb1") -> 弹出系统授权框，结束后回调
 *                                          window.__linrenHostResult("cb1", {"name":"camera","status":"granted|denied|unsupported"})
 */
internal object LinrenHostPermissions {
    val NAMES = listOf("camera", "microphone", "location", "notifications", "clipboard")

    fun androidPermission(name: String): String? = when (name) {
        "camera" -> Manifest.permission.CAMERA
        "microphone" -> Manifest.permission.RECORD_AUDIO
        "location" -> Manifest.permission.ACCESS_FINE_LOCATION
        "notifications" -> if (Build.VERSION.SDK_INT >= 33) "android.permission.POST_NOTIFICATIONS" else null
        else -> null
    }

    /** granted：已授权；prompt：可弹系统框；unsupported：当前系统/宿主不支持该权限。 */
    fun status(ctx: Context, name: String): String {
        if (name == "clipboard") return "granted"
        if (name == "notifications" && Build.VERSION.SDK_INT < 33) return "granted"
        val perm = androidPermission(name) ?: return "unsupported"
        return if (ContextCompat.checkSelfPermission(ctx, perm) == PackageManager.PERMISSION_GRANTED) "granted" else "prompt"
    }
}

@SuppressLint("JavascriptInterface")
internal class LinrenHostBridge(
    private val activity: Activity,
    private val cfg: LinrenConfig,
    private val dir: String,
    private val file: String,
) {
    var webRef: WebView? = null

    /** 由预览页注入：请求某个权限，结果回调 status 字符串。 */
    var onRequest: ((name: String, done: (String) -> Unit) -> Unit)? = null

    private val queue = ArrayDeque<JSONObject>()
    private val lock = Any()
    private var sending = false
    private val lastStatus = HashMap<String, String>()

    @JavascriptInterface
    fun permissions(): String = JSONArray(LinrenHostPermissions.NAMES).toString()

    @JavascriptInterface
    fun status(name: String): String {
        val n = name.trim().lowercase()
        val st = LinrenHostPermissions.status(activity, n)
        // 同状态只回报一次，避免页面轮询 status 刷爆报告
        val changed = synchronized(lock) {
            if (lastStatus[n] == st) false else { lastStatus[n] = st; true }
        }
        if (changed) reportEvent("check", n, st, "", "bridge")
        return JSONObject().apply {
            put("name", n)
            put("status", st)
        }.toString()
    }

    @JavascriptInterface
    fun request(name: String, callbackId: String) {
        val n = name.trim().lowercase()
        activity.runOnUiThread {
            val handler = onRequest
            if (handler == null) {
                reportEvent("permission", n, "unsupported", "宿主未就绪", "bridge")
                deliver(callbackId, n, "unsupported")
                return@runOnUiThread
            }
            handler(n) { status ->
                reportEvent("permission", n, status, "", "bridge")
                deliver(callbackId, n, status)
            }
        }
    }

    /** 页面脚本/原生侧回传的运行时事件（权限结果、JS 报错、console.error 等）。 */
    @JavascriptInterface
    fun report(type: String?, payload: String?) {
        val t = (type ?: "").trim().lowercase()
        val p = runCatching { JSONObject(payload ?: "{}") }.getOrElse { JSONObject() }
        val msg = p.optString("message")
        val name = p.optString("name")
        val status = p.optString("status").lowercase()
        val source = p.optString("source").ifBlank { "page" }
        val safeType = if (t in setOf("permission", "check", "media", "console", "error",
                "lifecycle", "device", "layout")) t else "event"
        reportEvent(safeType, name, status, msg, source, p.optJSONObject("data"))
    }

    /** 内部与原生回调统一走这里：入队 + 异步批量 POST 给本机 agent（/api/workspace/preview-report）。 */
    internal fun reportEvent(
        type: String,
        name: String = "",
        status: String = "",
        message: String = "",
        source: String = "bridge",
        data: JSONObject? = null,
    ) {
        val ev = JSONObject().apply {
            put("type", type)
            put("name", name.take(40))
            put("status", status.take(20))
            put("message", message.replace("\n", " ").take(400))
            put("source", source.take(20))
            put("file", file)
            put("ts", System.currentTimeMillis() / 1000.0)
            if (data != null) put("data", data)
        }
        synchronized(lock) {
            if (queue.size >= 200) queue.removeFirst()
            queue.addLast(ev)
            if (sending) return
            sending = true
        }
        runCatching { Thread { drain() }.start() }
    }

    private fun drain() {
        while (true) {
            val batch = ArrayList<JSONObject>()
            synchronized(lock) {
                while (batch.size < 20 && queue.isNotEmpty()) batch.add(queue.removeFirst())
                if (batch.isEmpty()) {
                    sending = false
                    return
                }
            }
            postBatch(batch)
        }
    }

    private fun postBatch(batch: List<JSONObject>) {
        val conn = runCatching {
            (java.net.URL(cfg.origin + "/api/workspace/preview-report").openConnection()
                as java.net.HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = 4000
                readTimeout = 6000
                doOutput = true
                setRequestProperty("Content-Type", "application/json")
                setRequestProperty("Accept", "application/json")
                if (cfg.token.isNotEmpty()) setRequestProperty("X-Linren-Token", cfg.token)
                setRequestProperty("X-Linren-Session", cfg.sessionId)
            }
        }.getOrNull() ?: return
        try {
            val body = JSONObject().apply {
                put("dir", dir)
                put("file", file)
                put("events", JSONArray(batch))
            }.toString()
            conn.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
            conn.responseCode
            runCatching { conn.errorStream?.close() }
        } catch (_: Exception) {
        } finally {
            runCatching { conn.disconnect() }
        }
    }

    internal fun deliver(callbackId: String, name: String, status: String) {
        val web = webRef ?: return
        val payload = JSONObject().apply {
            put("name", name)
            put("status", status)
        }.toString()
        val js = "window.__linrenHostResult&&window.__linrenHostResult(" +
            JSONObject.quote(callbackId) + "," + JSONObject.quote(payload) + ")"
        activity.runOnUiThread { runCatching { web.evaluateJavascript(js, null) } }
    }
}

/** 预览页加载完成后注入的运行期监听：把 JS 报错、console.error、getUserMedia 结果回传给 LinRen。 */
private const val PREVIEW_HOOK_JS = """(function(){
  try {
    if (window.__linrenTestHook) return;
    window.__linrenTestHook = true;
    function rep(type, payload){
      try { if (window.LinRenHost && LinRenHost.report) LinRenHost.report(type, JSON.stringify(payload || {})); } catch(e){}
    }
    window.addEventListener('error', function(e){
      var t = e && e.target;
      if (t && t !== window && (t.src || t.href)) {
        rep('error', {message: '资源加载失败: ' + (t.src || t.href), source: 'page'});
      } else {
        rep('error', {message: (e && e.message || '未知错误') + ' @ ' + (e && e.filename || '') + ':' + (e && e.lineno || 0), source: 'page'});
      }
    }, true);
    window.addEventListener('unhandledrejection', function(e){
      var r = e && e.reason;
      rep('error', {message: '未处理的 Promise 拒绝: ' + String(r && (r.message || r) || ''), source: 'page'});
    });
    try {
      var ce = console.error;
      console.error = function(){
        try { rep('console', {message: Array.prototype.slice.call(arguments).map(function(x){ return String(x); }).join(' '), source: 'page'}); } catch(e){}
        return ce.apply(console, arguments);
      };
    } catch(e){}
    try {
      var md = navigator.mediaDevices;
      if (md && md.getUserMedia) {
        var gu = md.getUserMedia.bind(md);
        md.getUserMedia = function(c){
          return gu(c).then(function(s){
            rep('media', {name: 'camera+microphone', status: 'granted', message: 'getUserMedia 成功', source: 'page'});
            return s;
          }, function(err){
            var nm = (err && err.name) ? err.name : 'Error';
            var denied = (nm === 'NotAllowedError' || nm === 'PermissionDeniedError' || nm === 'SecurityError');
            rep('media', {name: 'camera+microphone', status: denied ? 'denied' : 'error', message: nm + ': ' + (err && err.message || ''), source: 'page'});
            throw err;
          });
        };
      }
    } catch(e){}
    rep('lifecycle', {message: '页面加载完成', source: 'page'});

    // 运行期视觉探测：把真实 WebView 视口、屏幕参数、控件布局问题一并回传给 AI，
    // 不再只靠「页面加载完成」就判定页面正确。
    function probeLayout(){
      try {
        var doc = document.documentElement, body = document.body;
        var vv = window.visualViewport || {};
        var data = {
          ua: (navigator.userAgent || '').slice(0, 220),
          screen: (window.screen && screen.width || 0) + 'x' + (window.screen && screen.height || 0),
          inner: (window.innerWidth || 0) + 'x' + (window.innerHeight || 0),
          doc: (doc.scrollWidth || 0) + 'x' + (doc.scrollHeight || 0),
          dpr: window.devicePixelRatio || 0,
          visualViewport: (vv.width || 0) + 'x' + (vv.height || 0) + '@' + (vv.scale || 1),
          orientation: (window.screen && screen.orientation && screen.orientation.type) || String(window.orientation || '')
        };
        // 内容可见性统计：DOM 有内容却整页空白时，光看几何（overflow/overlap）发现不了
        var bodyText = '';
        try { bodyText = String((body && body.innerText) || '').replace(/\s+/g, ' ').trim(); } catch(e){}
        var visibleNodes = 0, offscreenNodes = 0, nodes = document.querySelectorAll('body *');
        for (var ni = 0; ni < nodes.length && ni < 400; ni++) {
          var nd = nodes[ni], cs2 = window.getComputedStyle ? getComputedStyle(nd) : null;
          if (cs2 && (cs2.display === 'none' || cs2.visibility === 'hidden' || parseFloat(cs2.opacity || '1') === 0)) continue;
          var rr = nd.getBoundingClientRect();
          if (rr.width < 1 || rr.height < 1) continue;
          visibleNodes++;
          if (rr.bottom < 0 || rr.right < 0 || rr.top > (window.innerHeight || 0) || rr.left > (window.innerWidth || 0)) offscreenNodes++;
        }
        data.text = bodyText.length;
        data.visible = visibleNodes;
        data.offscreen = offscreenNodes;
        rep('device', {message: JSON.stringify(data), data: data, source: 'probe'});

        var issues = [];
        if (visibleNodes === 0 && bodyText.length === 0) {
          issues.push({name: 'blank-page', status: 'error', message: '页面没有任何可见内容（DOM 为空或全部不可见）'});
        } else if (visibleNodes > 0 && offscreenNodes >= visibleNodes) {
          issues.push({name: 'all-offscreen', status: 'error', message: '所有可见元素都在视口之外: ' + offscreenNodes + '/' + visibleNodes + '（视口 ' + (window.innerWidth || 0) + 'x' + (window.innerHeight || 0) + '）'});
        }
        var sw = Math.max(doc.scrollWidth || 0, (body && body.scrollWidth) || 0);
        if (sw > (window.innerWidth || 0) + 1) {
          issues.push({name: 'overflow-x', status: 'error', message: '横向溢出 ' + sw + 'px > 视口 ' + window.innerWidth + 'px'});
        }
        var sh = Math.max(doc.scrollHeight || 0, (body && body.scrollHeight) || 0);
        if (sh > (window.innerHeight || 0) + 1) {
          issues.push({name: 'overflow-y', status: 'warn', message: '内容高度 ' + sh + 'px 超出视口 ' + window.innerHeight + 'px（若非预期滚动需修）'});
        }
        var nodes = document.querySelectorAll('button,input,[role="button"],.btn,.key');
        var boxes = [];
        for (var i = 0; i < nodes.length && boxes.length < 60; i++) {
          var el = nodes[i], cs = window.getComputedStyle ? getComputedStyle(el) : {};
          if (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') continue;
          var r = el.getBoundingClientRect();
          if (r.width < 1 || r.height < 1) continue;
          var label = String(el.textContent || el.value || el.getAttribute('aria-label') || '').trim().slice(0, 12);
          if (r.width < 40 || r.height < 40) {
            issues.push({name: 'tap-target', status: 'error', message: '点击区域过小: ' + label + ' ' + Math.round(r.width) + 'x' + Math.round(r.height) + 'px (<40px)'});
          }
          if (r.right > (window.innerWidth || 0) + 1 || r.left < -1 || r.bottom > (window.innerHeight || 0) + 1 || r.top < -1) {
            issues.push({name: 'viewport-cut', status: 'error', message: '控件超出视口: ' + label + ' @' + Math.round(r.left) + ',' + Math.round(r.top) + ' ' + Math.round(r.width) + 'x' + Math.round(r.height)});
          }
          boxes.push({el: el, r: r, label: label});
        }
        for (var a = 0; a < boxes.length; a++) {
          for (var b = a + 1; b < boxes.length; b++) {
            if (boxes[a].el.contains(boxes[b].el) || boxes[b].el.contains(boxes[a].el)) continue;
            var ra = boxes[a].r, rb = boxes[b].r;
            var ix = Math.max(0, Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left));
            var iy = Math.max(0, Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top));
            var area = ix * iy, minArea = Math.min(ra.width * ra.height, rb.width * rb.height);
            if (minArea > 0 && area / minArea > 0.3) {
              issues.push({name: 'overlap', status: 'error', message: '控件重叠: ' + boxes[a].label + ' / ' + boxes[b].label});
            }
          }
        }
        if (!issues.length) {
          rep('layout', {message: '布局探测通过：视口 ' + data.inner + '，文档 ' + data.doc + '，可见节点 ' + visibleNodes + '，文本 ' + bodyText.length + ' 字', status: 'ok', source: 'probe'});
        } else {
          issues.slice(0, 12).forEach(function(x){
            rep('layout', {name: x.name, status: x.status, message: x.message, source: 'probe'});
          });
        }
      } catch(e){}
    }
    setTimeout(probeLayout, 450);
    var probeTimer = null;
    function scheduleProbe(){ clearTimeout(probeTimer); probeTimer = setTimeout(probeLayout, 350); }
    window.addEventListener('resize', scheduleProbe);
    window.addEventListener('orientationchange', function(){ setTimeout(probeLayout, 600); });
  } catch(e){}
})();"""

private fun reportBridge(
    bridge: LinrenHostBridge?,
    type: String,
    name: String,
    status: String,
    message: String,
    source: String,
) {
    runCatching { bridge?.reportEvent(type, name, status, message, source) }
}

/** 画面里「非主色」像素的占比：整块只有一种背景色时接近 0，有内容时明显大于 0。 */
private fun contentPixelRatio(bmp: Bitmap): Float {
    val step = maxOf(1, minOf(bmp.width, bmp.height) / 70)
    val counts = HashMap<Int, Int>()
    var total = 0
    var y = step / 2
    while (y < bmp.height) {
        var x = step / 2
        while (x < bmp.width) {
            val c = bmp.getPixel(x, y)
            // 量化到 4bit/通道：抗锯齿/轻微色差不至于被当成内容
            val key = ((c shr 16 and 0xF0) shl 16) or ((c shr 8 and 0xF0) shl 8) or (c and 0xF0)
            counts[key] = (counts[key] ?: 0) + 1
            total++
            x += step
        }
        y += step
    }
    if (total <= 0) return 0f
    val maxCount = counts.values.maxOrNull() ?: 0
    return 1f - maxCount.toFloat() / total
}

/**
 * 全屏 HTML 预览页：原生 WebView 加载本机 agent 的预览静态目录。
 * 页面内相对资源（css/js/图片）走 /api/preview/<dir>/...，可正常加载；
 * 页面申请相机/麦克风/定位/通知时，通过 LinRenHost 桥走 Android 运行时权限。
 */
@SuppressLint("SetJavaScriptEnabled")
@Composable
internal fun PreviewOverlay(target: PreviewTarget, onClose: () -> Unit) {
    val ctx = LocalContext.current
    val activity = ctx as? Activity
    var webView by remember { mutableStateOf<WebView?>(null) }
    var loading by remember { mutableStateOf(true) }
    var slowLoad by remember { mutableStateOf(false) }
    var loadError by remember { mutableStateOf("") }
    val bridge = remember(target.url) { activity?.let { LinrenHostBridge(it, target.cfg, target.dir, target.file) } }
    val auditState = remember(target.url) { intArrayOf(0) }

    /**
     * 画面真实性校验：DOM 布局正常不代表屏幕上真的画出来了（Compose 里的 WebView 偶发只画背景色）。
     * 用 PixelCopy 抓窗口里 WebView 那块的真实像素：若整块只有背景色，先强制重排重绘复查一次，
     * 仍为空白才上报 layout/blank-screen（后端判定 layout_issue，关闭预览后自动反馈）。
     */
    fun auditRendered(web: WebView, retry: Boolean) {
        val act = activity ?: return
        if (auditState[0] >= 2) return
        val w = web.width
        val h = web.height
        if (w < 24 || h < 24) return
        val loc = IntArray(2)
        runCatching { web.getLocationInWindow(loc) }
        if (loc[0] < 0 || loc[1] < 0) return
        val bitmap = runCatching { Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888) }.getOrNull() ?: return
        val rect = Rect(loc[0], loc[1], loc[0] + w, loc[1] + h)
        val handler = Handler(Looper.getMainLooper())
        runCatching {
            PixelCopy.request(act.window, rect, bitmap, { result ->
                val blank = result == PixelCopy.SUCCESS && contentPixelRatio(bitmap) < 0.004f
                runCatching { bitmap.recycle() }
                if (!blank) return@request
                if (!retry) {
                    // 等首屏/字体/合成稳定后再复查一次
                    handler.postDelayed({
                        runCatching { web.requestLayout(); web.invalidate() }
                        auditRendered(web, true)
                    }, 600)
                    return@request
                }
                // 先确认 DOM 确实有文字：少于 4 字是「本来就没内容 / 脚本没跑」，
                // 交给探针的 blank-page 判定，不在这里反复重载
                runCatching {
                    web.evaluateJavascript(
                        "(function(){try{return String((((document.body&&document.body.innerText)||'').replace(/\\s+/g,'')).length)}catch(e){return '0'}})()"
                    ) { raw ->
                        val len = raw?.trim('"')?.toIntOrNull() ?: 0
                        // 少于 4 字说明 DOM 本身就没内容（脚本没跑/空页），交给探针 blank-page
                        if (len >= 4) {
                            if (auditState[0] == 0) {
                                // 像素仍空白：切软件绘制层 + 重载一次自愈（绕开 GPU 合成层不出画面）
                                auditState[0] = 1
                                runCatching {
                                    web.setLayerType(View.LAYER_TYPE_SOFTWARE, null)
                                    web.reload()
                                }
                            } else if (auditState[0] == 1) {
                                auditState[0] = 2
                                bridge?.reportEvent(
                                    "layout", "blank-screen", "error",
                                    "WebView 实际画面为空白：页面 DOM 有 $len 字，但屏幕像素只有背景色（未绘制）",
                                    "pixel",
                                )
                            }
                        }
                    }
                }
            }, handler)
        }.onFailure { runCatching { bitmap.recycle() } }
    }

    // 运行时权限请求：同一时刻只弹一个系统框，结果回来后按调用来源（页面桥 / WebView 媒体请求）分发
    var pendingName by remember { mutableStateOf<String?>(null) }
    var pendingCallback by remember { mutableStateOf<((String) -> Unit)?>(null) }
    var webRequest by remember { mutableStateOf<PermissionRequest?>(null) }
    var webNeeded by remember { mutableStateOf<List<String>>(emptyList()) }
    // 系统权限框一次只能弹一个：用自增序号触发 LaunchedEffect，回调里可以继续排下一次申请
    var askSeq by remember { mutableStateOf(0) }
    var permAsk by remember { mutableStateOf<Pair<Int, String>?>(null) }

    fun askPermission(perm: String) {
        askSeq += 1
        permAsk = askSeq to perm
    }

    val permLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        val webReq = webRequest
        val need = webNeeded
        val mediaLabel = need.joinToString("+").ifBlank { "camera+microphone" }
        if (webReq != null) {
            // WebView 媒体请求：可能同时要摄像头+麦克风，缺哪个就继续申请哪个；
            // 任一被用户拒绝就直接对 WebView 拒绝，不再循环弹窗
            val remaining = if (granted) {
                need.filter { LinrenHostPermissions.status(ctx, it) != "granted" }
            } else {
                emptyList()
            }
            if (!granted) {
                runCatching { webReq.deny() }
                reportBridge(bridge, "media", mediaLabel, "denied", "用户拒绝 WebView 媒体权限", "webview")
                webRequest = null
                webNeeded = emptyList()
            } else if (remaining.isEmpty()) {
                runCatching { webReq.grant(webReq.resources) }
                reportBridge(bridge, "media", mediaLabel, "granted", "WebView 媒体权限已放行", "webview")
                webRequest = null
                webNeeded = emptyList()
            } else {
                val nextPerm = LinrenHostPermissions.androidPermission(remaining.first())
                if (nextPerm == null) {
                    runCatching { webReq.deny() }
                    webRequest = null
                    webNeeded = emptyList()
                } else {
                    webNeeded = remaining
                    askPermission(nextPerm)
                }
            }
        } else {
            val cb = pendingCallback
            val name = pendingName
            pendingCallback = null
            pendingName = null
            if (cb != null && name != null) {
                cb(if (granted) "granted" else "denied")
            }
        }
    }

    LaunchedEffect(permAsk) {
        val ask = permAsk
        if (ask != null) {
            permAsk = null
            permLauncher.launch(ask.second)
        }
    }

    DisposableEffect(target.url) {
        onDispose {
            // 关闭预览时队列里还没发完的事件继续由后台线程发完，不丢
            bridge?.webRef = null
        }
    }

    // 加载遮罩兜底：外链资源被墙/慢时 onPageFinished 可能迟迟不回调，8 秒后先撤遮罩显示已渲染内容
    LaunchedEffect(loading, target.url) {
        if (loading) {
            delay(8000)
            if (loading) {
                loading = false
                slowLoad = true
            }
        }
    }

    Box(Modifier.fillMaxSize().background(PgBg)) {
        Column(Modifier.fillMaxSize()) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Box(
                    Modifier.size(40.dp).clip(CircleShape).background(PgCard2)
                        .clickable { onClose() },
                    contentAlignment = Alignment.Center,
                ) { Text("←", color = PgText, fontSize = 17.sp) }
                Column(Modifier.weight(1f)) {
                    Text(
                        target.title.ifBlank { target.file },
                        color = PgText,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        "预览 · ${target.dir}/${target.file}",
                        color = PgMute,
                        fontSize = 10.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                Box(
                    Modifier.clip(RoundedCornerShape(999.dp)).background(PgCard2)
                        .clickable {
                            loadError = ""
                            slowLoad = false
                            loading = true
                            webView?.reload()
                        }
                        .padding(horizontal = 10.dp, vertical = 5.dp),
                ) { Text("刷新", color = PgText, fontSize = 11.sp) }
            }
            Box(Modifier.fillMaxWidth().height(1.dp).background(PgLine))
            if (slowLoad) {
                Column(
                    Modifier.fillMaxWidth().background(Color(0x33F59E0B))
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                ) {
                    Text(
                        "页面加载较慢：部分外部资源可能未返回，已先显示已加载内容（可点右上角刷新重试）",
                        color = Color(0xFFFBBF24),
                        fontSize = 10.5.sp,
                        lineHeight = 14.sp,
                    )
                }
            }
            if (target.warnings.isNotEmpty()) {
                Column(
                    Modifier.fillMaxWidth().background(Color(0x33F59E0B))
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                ) {
                    Text(
                        "预览提示：" + target.warnings.joinToString("；"),
                        color = Color(0xFFFBBF24),
                        fontSize = 10.5.sp,
                        lineHeight = 14.sp,
                        maxLines = 3,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }

            Box(Modifier.weight(1f).fillMaxWidth()) {
                if (activity != null && bridge != null) {
                    key(target.url) {
                    AndroidView(
                        factory = { c ->
                            WebView(c).apply {
                                settings.javaScriptEnabled = true
                                // 让 <meta name="viewport" content="width=device-width"> 生效，
                                // 否则 WebView 可能按桌面宽视口排版再整体缩小，AI 按 CSS 像素写就会错位
                                settings.useWideViewPort = true
                                // 配合 useWideViewPort：页面宽度大于视口时自动缩到屏宽。
                                // 之前设 false，遇到没有 viewport 声明的页面会按 980px 排版、只露出左上角空白。
                                settings.loadWithOverviewMode = true
                                settings.setSupportZoom(false)
                                settings.textZoom = 100
                                settings.builtInZoomControls = false
                                settings.displayZoomControls = false
                                settings.domStorageEnabled = true
                                settings.databaseEnabled = true
                                settings.allowFileAccess = false
                                settings.allowContentAccess = false
                                settings.cacheMode = WebSettings.LOAD_NO_CACHE
                                settings.mediaPlaybackRequiresUserGesture = false
                                // 本机预览是 http 页面：允许页面内的 http/https 子资源混载，避免被 WebView 拦截成空白
                                settings.mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
                                addJavascriptInterface(bridge, "LinRenHost")
                                webViewClient = object : WebViewClient() {
                                    override fun onPageFinished(view: WebView?, url: String?) {
                                        loading = false
                                        // 注入运行期监听（JS 报错 / console.error / getUserMedia 结果）回传 LinRen
                                        runCatching { view?.evaluateJavascript(PREVIEW_HOOK_JS, null) }
                                        // 首屏稳一点再校验真实像素（SPA 首屏渲染常见需 0.5~1s）
                                        view?.postDelayed({
                                            runCatching {
                                                view.requestLayout()
                                                view.invalidate()
                                            }
                                            auditRendered(view, false)
                                        }, 900)
                                    }

                                    override fun onReceivedHttpError(
                                        view: WebView?,
                                        request: WebResourceRequest?,
                                        errorResponse: WebResourceResponse?,
                                    ) {
                                        val code = errorResponse?.statusCode ?: 0
                                        val url = request?.url?.toString() ?: ""
                                        if (request?.isForMainFrame == true && code >= 400) {
                                            loading = false
                                            loadError = "预览页加载失败：HTTP $code"
                                        }
                                        runCatching {
                                            bridge?.reportEvent("error", "", "error",
                                                "预览资源返回 HTTP $code：$url", "webview")
                                        }
                                    }

                                    override fun onReceivedError(
                                        view: WebView?,
                                        request: WebResourceRequest?,
                                        error: WebResourceError?,
                                    ) {
                                        if (request?.isForMainFrame == true) {
                                            loading = false
                                            loadError = "预览页加载失败：${error?.description ?: "未知错误"}"
                                        }
                                        runCatching {
                                            bridge?.reportEvent("error", "", "error",
                                                "预览资源加载失败：${error?.description ?: "未知错误"} ${request?.url ?: ""}", "webview")
                                        }
                                    }
                                }
                                webChromeClient = object : WebChromeClient() {
                                    override fun onPermissionRequest(request: PermissionRequest?) {
                                        if (request == null) return
                                        val names = request.resources.mapNotNull { r ->
                                            when {
                                                r.contains("VIDEO_CAPTURE") -> "camera"
                                                r.contains("AUDIO_CAPTURE") -> "microphone"
                                                else -> null
                                            }
                                        }.distinct()
                                        val missing = names.filter {
                                            LinrenHostPermissions.status(ctx, it) != "granted"
                                        }
                                        val permLabel = names.joinToString("+").ifBlank { "camera+microphone" }
                                        if (missing.isEmpty()) {
                                            runCatching { request.grant(request.resources) }
                                            runCatching {
                                                bridge?.reportEvent("media", permLabel, "granted",
                                                    "WebView 媒体权限已放行", "webview")
                                            }
                                            return
                                        }
                                        val perm = LinrenHostPermissions.androidPermission(missing.first())
                                        if (perm == null) {
                                            runCatching { request.deny() }
                                            runCatching {
                                                bridge?.reportEvent("media", permLabel, "unsupported",
                                                    "系统不支持 ${missing.first()}", "webview")
                                            }
                                            return
                                        }
                                        webRequest = request
                                        webNeeded = missing
                                        askPermission(perm)
                                    }
                                }
                                bridge.webRef = this
                                // 不在 0x0 尺寸时 loadUrl：Compose 刚创建的 WebView 还没测量，
                                // 等尺寸就绪再加载，避免首帧按错误视口排版/不绘制。
                                var started = false
                                fun startLoad() {
                                    if (started) return
                                    if (width <= 0 || height <= 0) return
                                    started = true
                                    loadUrl(target.url)
                                }
                                addOnLayoutChangeListener { _, l, t, r, b, _, _, _, _ ->
                                    if (!started && r - l > 0 && b - t > 0) startLoad()
                                }
                                post { startLoad() }
                            }.also { webView = it }
                        },
                        update = { web ->
                            bridge.webRef = web
                            bridge.onRequest = { name, done ->
                                when (LinrenHostPermissions.status(ctx, name)) {
                                    "granted" -> done("granted")
                                    "unsupported" -> done("unsupported")
                                    else -> {
                                        val perm = LinrenHostPermissions.androidPermission(name)
                                        if (perm == null) {
                                            done("unsupported")
                                        } else {
                                            pendingName = name
                                            pendingCallback = done
                                            askPermission(perm)
                                        }
                                    }
                                }
                            }
                        },
                        // 预览关掉就销毁 WebView：多次进预览残留实例会占渲染进程，后续页面容易白屏
                        onRelease = { web ->
                            bridge.webRef = null
                            // 预览关闭即清掉该页的 IndexedDB/localStorage/缓存，避免跨会话残留
                            clearPreviewWebData(web.context, web)
                            runCatching { (web.parent as? ViewGroup)?.removeView(web) }
                            runCatching { web.destroy() }
                            webView = null
                        },
                        modifier = Modifier.fillMaxSize(),
                    )
                    }
                } else {
                    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                        Text("当前环境不支持网页预览", color = PgDim, fontSize = 12.sp)
                    }
                }
                if (loading && loadError.isEmpty()) {
                    Box(
                        Modifier.fillMaxSize().background(Color(0x99000000)),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text("正在加载预览…", color = PgText, fontSize = 12.5.sp)
                    }
                }
                if (loadError.isNotEmpty()) {
                    Box(
                        Modifier.fillMaxSize().background(PgBg),
                        contentAlignment = Alignment.Center,
                    ) {
                        Column(horizontalAlignment = Alignment.CenterHorizontally) {
                            Text(loadError, color = PgRed, fontSize = 12.5.sp)
                            Spacer(Modifier.height(10.dp))
                            Box(
                                Modifier.clip(RoundedCornerShape(999.dp)).background(PgCard2)
                                    .clickable {
                                        loadError = ""
                                        loading = true
                                        webView?.reload()
                                    }
                                    .padding(horizontal = 14.dp, vertical = 6.dp),
                            ) { Text("重试", color = PgText, fontSize = 11.5.sp) }
                        }
                    }
                }
            }
        }
    }
}

package dev.ai.elements.ui.code

import dev.ai.elements.ui.icons.AiIcons
import android.annotation.SuppressLint
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.view.ViewGroup
import androidx.compose.runtime.key
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.unit.sp
import androidx.compose.material3.TextButton
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.ExperimentalMaterial3ExpressiveApi
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.LinearWavyProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import dev.ai.elements.ui.R

/**
 * A generated artifact — a document, code file, chart… (AI Elements
 * `<Artifact>`): a titled card with header actions and free-form content.
 */
@Composable
fun Artifact(
    title: String,
    modifier: Modifier = Modifier,
    description: String? = null,
    actions: @Composable RowScope.() -> Unit = {},
    content: @Composable () -> Unit,
) {
    Surface(
        color = MaterialTheme.colorScheme.surfaceContainerLow,
        shape = MaterialTheme.shapes.large,
        modifier = modifier.fillMaxWidth(),
    ) {
        Column {
            Layout(
                modifier = Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 12.dp, bottom = 12.dp),
                content = {
                    Column {
                        Text(title, style = MaterialTheme.typography.titleMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        description?.let {
                            Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                                maxLines = 3, overflow = TextOverflow.Ellipsis)
                        }
                    }
                    Row(verticalAlignment = Alignment.CenterVertically, content = actions)
                },
            ) { children, constraints ->
                val loose = constraints.copy(minWidth = 0, minHeight = 0)
                val controls = children[1].measure(loose)
                val gap = if (controls.width == 0) 0 else 10.dp.roundToPx()
                val space = (loose.maxWidth - controls.width - gap).coerceAtLeast(0)
                val stacked = controls.width > 0 && space < 144.sp.roundToPx()
                val heading = children[0].measure(if (stacked) loose else loose.copy(maxWidth = space))
                val width = if (constraints.hasBoundedWidth) constraints.maxWidth else
                    maxOf(constraints.minWidth, heading.width + gap + controls.width)
                val height = if (stacked) heading.height + gap + controls.height else maxOf(heading.height, controls.height)
                layout(width, height.coerceIn(constraints.minHeight, constraints.maxHeight)) {
                    heading.placeRelative(0, if (stacked) 0 else (height - heading.height) / 2)
                    controls.placeRelative(if (stacked) 0 else width - controls.width,
                        if (stacked) heading.height + gap else (height - controls.height) / 2)
                }
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f))
            Box(Modifier.padding(12.dp)) { content() }
        }
    }
}

/**
 * A live preview of trusted HTML or a URL (AI Elements `<WebPreview>`):
 * navigation bar with back, reload and open-in-browser actions.
 * [html] takes precedence over [url]. A content change resets history. Size and theme changes do not.
 * JavaScript and network access are available. For untrusted content, use a host-controlled viewer.
 */
@OptIn(ExperimentalMaterial3ExpressiveApi::class)
@SuppressLint("SetJavaScriptEnabled")
@Composable
fun WebPreview(
    url: String,
    modifier: Modifier = Modifier,
    html: String? = null,
    height: Dp = 360.dp,
) {
    // Distinguish inline markup from an identical URL string. Never reuse history across documents.
    key(html != null, html ?: url) {
        var generation by remember { mutableIntStateOf(0) }
        key(generation) { PreviewSession(url, html, height, modifier) { generation++ } }
    }
}

@OptIn(ExperimentalMaterial3ExpressiveApi::class)
@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun PreviewSession(url: String, html: String?, height: Dp, modifier: Modifier, retry: () -> Unit) {
    var lost by remember { mutableStateOf(false) }
    if (lost) {
        Column(modifier.fillMaxWidth().padding(16.dp)) {
            Text(stringResource(R.string.ai_preview_closed))
            TextButton(onClick = retry) { Text(stringResource(R.string.ai_retry)) }
        }
        return
    }
    val uriHandler = LocalUriHandler.current
    var webView by remember { mutableStateOf<WebView?>(null) }
    var currentUrl by remember { mutableStateOf(url) }
    var canGoBack by remember { mutableStateOf(false) }
    var openFailed by remember { mutableStateOf(false) }
    var progress by remember { mutableIntStateOf(0) }

    Surface(
        color = MaterialTheme.colorScheme.surfaceContainerLow,
        shape = MaterialTheme.shapes.large,
        modifier = modifier.fillMaxWidth(),
    ) {
        Column {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(4.dp)) {
                IconButton(onClick = { webView?.takeIf { it.canGoBack() }?.goBack() }, enabled = canGoBack, shapes = IconButtonDefaults.shapes()) {
                    Icon(AiIcons.ArrowBack, stringResource(R.string.ai_back), Modifier.size(20.dp))
                }
                IconButton(onClick = { webView?.reload() }, shapes = IconButtonDefaults.shapes()) {
                    Icon(AiIcons.Refresh, stringResource(R.string.ai_reload), Modifier.size(20.dp))
                }
                Surface(
                    color = MaterialTheme.colorScheme.surfaceContainerHighest,
                    shape = MaterialTheme.shapes.extraLarge,
                    modifier = Modifier.weight(1f),
                ) {
                    Text(
                        if (html != null) stringResource(R.string.ai_inline_page) else currentUrl,
                        style = MaterialTheme.typography.bodySmall,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                    )
                }
                IconButton(
                    onClick = {
                        openFailed = try {
                            uriHandler.openUri(currentUrl)
                            false
                        } catch (_: IllegalArgumentException) { true }
                        catch (_: SecurityException) { true }
                        catch (_: android.content.ActivityNotFoundException) { true }
                    },
                    enabled = html == null,
                    shapes = IconButtonDefaults.shapes(),
                ) { Icon(AiIcons.OpenInNew, stringResource(R.string.ai_open_in_browser), Modifier.size(20.dp)) }
            }
            if (openFailed) Text(stringResource(R.string.ai_browser_error),
                Modifier.padding(horizontal = 12.dp), color = MaterialTheme.colorScheme.error)
            if (progress in 1..99) {
                LinearWavyProgressIndicator(progress = { progress / 100f }, modifier = Modifier.fillMaxWidth())
            }
            AndroidView(
                factory = { context ->
                    WebView(context).apply {
                        layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
                        settings.javaScriptEnabled = true
                        settings.domStorageEnabled = true
                        webViewClient = object : WebViewClient() {
                            override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
                                if (webView === view) {
                                    webView = null
                                    lost = true
                                }
                                return true
                            }
                            override fun doUpdateVisitedHistory(view: WebView, url: String, isReload: Boolean) {
                                if (webView !== view) return
                                canGoBack = view.canGoBack()
                                openFailed = false
                                if (html == null) currentUrl = url
                            }
                        }
                        webChromeClient = object : WebChromeClient() {
                            override fun onProgressChanged(view: WebView, newProgress: Int) {
                                if (webView === view) progress = newProgress
                            }
                        }
                        webView = this
                        if (html != null) loadDataWithBaseURL(null, html, "text/html", "utf-8", null) else loadUrl(url)
                    }
                },
                onRelease = { view ->
                    if (webView === view) webView = null
                    view.destroy()
                },
                modifier = Modifier.fillMaxWidth().height(height),
            )
        }
    }
}

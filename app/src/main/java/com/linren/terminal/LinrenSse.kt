package com.linren.terminal

import dev.ai.elements.core.chat.ChatBackendException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.SocketException
import java.net.SocketTimeoutException
import java.net.URL

/**
 * 本机 linren-agent 的 SSE 客户端（/api/ai/ 下的接口与 /api/exec）。
 *
 * 协议：POST 一行 JSON，响应是 `data: {json}\n\n` 帧（后端每 10s 还会发 `: ping` 心跳注释帧）。
 * [stream] 在读取过程中逐帧回调 [onEvent]；返回 false 表示这一段流不再读下去，
 * 调用方随后按返回的 [Redirect] 换一个端点续跑（审批 → /api/ai/approve，提问/计划 → /api/ai/answer）。
 *
 * 读超时设为 45s，并依赖服务端心跳保持活跃。之前用 500ms/2s 短轮询检查取消，
 * 在 Android 的 HttpURLConnection 上读超时会直接把底层流/连接判死，后续读取变成
 * Socket closed，既会误报 `[错误] Socket closed`，也会把长任务静默截断成“没有返回内容”。
 * 现在取消改为主动 [abortActive] 断开当前连接，不再靠短轮询。
 */
internal object LinrenSse {

    /** 换端点续跑的信号：当前这段 SSE 会被主动断开。 */
    class Redirect(val path: String, val body: JSONObject) : Exception()

    private const val READ_TIMEOUT_MS = 45_000

    @Volatile
    private var active: HttpURLConnection? = null

    /** 用户点停止 / 切换会话时主动断开正在进行的 SSE 读，避免阻塞读等到超时。 */
    fun abortActive() {
        runCatching { active?.disconnect() }
    }

    private fun open(cfg: LinrenConfig, path: String, body: JSONObject): HttpURLConnection =
        (URL(cfg.origin + path).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 15_000
            readTimeout = READ_TIMEOUT_MS
            doOutput = true
            setRequestProperty("Content-Type", "application/json")
            setRequestProperty("Accept", "text/event-stream")
            if (cfg.token.isNotEmpty()) setRequestProperty("X-Linren-Token", cfg.token)
            setRequestProperty("X-Linren-Session", cfg.sessionId)
            if (cfg.apiKey.isNotEmpty()) setRequestProperty("Authorization", "Bearer ${cfg.apiKey}")
            val base = cfg.baseUrl.trimEnd('/')
            if (base.startsWith("http://") || base.startsWith("https://")) {
                setRequestProperty("X-Linren-Upstream", base)
            }
            outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
        }

    private fun errorMessage(text: String, code: Int): String {
        val trimmed = text.trim()
        if (trimmed.isEmpty()) return "HTTP $code"
        val parsed = runCatching { JSONObject(trimmed) }.getOrNull()
        if (parsed != null) {
            val msg = parsed.optString("message")
            if (msg.isNotBlank()) return msg
            val err = parsed.opt("error")
            if (err is JSONObject) {
                val m = err.optString("message")
                if (m.isNotBlank()) return m
                val c = err.optString("code")
                if (c.isNotBlank()) return c
            } else if (err != null && err.toString().isNotBlank()) {
                return err.toString()
            }
        }
        return trimmed.take(200)
    }

    /** 读一段 SSE。协程取消后最多一个轮询周期内退出阻塞读。 */
    private fun ioFailure(e: IOException): ChatBackendException = when (e) {
        is SocketTimeoutException -> ChatBackendException("连接超时，请检查网络后重试", e)
        else -> ChatBackendException("连接已中断，任务未完成，请重试", e)
    }

    suspend fun stream(
        cfg: LinrenConfig,
        path: String,
        body: JSONObject,
        onEvent: suspend (JSONObject) -> Boolean,
    ) = withContext(Dispatchers.IO) {
        val conn = try {
            open(cfg, path, body)
        } catch (e: IOException) {
            throw ioFailure(e)
        }
        active = conn
        try {
            val code = try {
                conn.responseCode
            } catch (e: IOException) {
                if (!currentCoroutineContext().isActive) throw CancellationException("stopped")
                throw ioFailure(e)
            }
            val contentType = conn.contentType.orEmpty()
            if (code !in 200..299 || !contentType.contains("text/event-stream", ignoreCase = true)) {
                val text = runCatching {
                    (if (code in 200..299) conn.inputStream else conn.errorStream)
                        ?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }
                }.getOrNull().orEmpty()
                throw ChatBackendException(errorMessage(text, code), statusCode = code)
            }
            val input = conn.inputStream
            val inbox = ByteArrayOutputStream()
            val data = StringBuilder()
            val chunk = ByteArray(4096)

            suspend fun dispatch(payload: String): Boolean {
                val json = runCatching { JSONObject(payload) }.getOrNull() ?: return true
                return onEvent(json)
            }

            suspend fun consume(lines: List<String>): Boolean {
                for (line in lines) {
                    when {
                        line.isEmpty() -> {
                            if (data.isNotEmpty()) {
                                val payload = data.toString()
                                data.setLength(0)
                                if (!dispatch(payload)) return false
                            }
                        }
                        line.startsWith("data:") -> data.append(line.removePrefix("data:").trimStart())
                    }
                }
                return true
            }

            fun drain(eof: Boolean): List<String> {
                val bytes = inbox.toByteArray()
                val lines = ArrayList<String>()
                var start = 0
                for (i in bytes.indices) {
                    if (bytes[i] == '\n'.code.toByte()) {
                        lines.add(String(bytes, start, i - start, Charsets.UTF_8).trimEnd('\r'))
                        start = i + 1
                    }
                }
                if (start > 0) {
                    inbox.reset()
                    inbox.write(bytes, start, bytes.size - start)
                }
                if (eof && inbox.size() > 0) {
                    lines.add(String(inbox.toByteArray(), Charsets.UTF_8).trimEnd('\r'))
                    inbox.reset()
                }
                return lines
            }

            while (true) {
                currentCoroutineContext().ensureActive()
                val n = try {
                    input.read(chunk)
                } catch (e: SocketTimeoutException) {
                    // 45s 内连心跳都没收到：连接真的失联，明确报错而不是静默结束
                    if (!currentCoroutineContext().isActive) throw CancellationException("stopped")
                    throw ioFailure(e)
                } catch (e: SocketException) {
                    if (!currentCoroutineContext().isActive) throw CancellationException("stopped")
                    throw ioFailure(e)
                } catch (e: IOException) {
                    // 服务端异常断开（如 chunked 响应没写完连接就关了）也归到这里，
                    // 统一给中文提示，不再把 Android OkHttp 的英文异常直接抛到对话里
                    if (!currentCoroutineContext().isActive) throw CancellationException("stopped")
                    throw ioFailure(e)
                }
                if (n < 0) break
                inbox.write(chunk, 0, n)
                if (!consume(drain(false))) return@withContext
            }
            // EOF：补出最后一行（可能没有换行）再用一个空行触发最后一帧
            if (!consume(drain(true) + listOf(""))) return@withContext
            if (data.isNotEmpty()) dispatch(data.toString())
        } finally {
            if (active === conn) active = null
            runCatching { conn.disconnect() }
        }
    }

    /** 一问一答式 POST（取消任务等），返回响应体文本。 */
    suspend fun postJson(cfg: LinrenConfig, path: String, body: JSONObject): String = withContext(Dispatchers.IO) {
        val conn = (URL(cfg.origin + path).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 15_000
            readTimeout = 15_000
            doOutput = true
            setRequestProperty("Content-Type", "application/json")
            setRequestProperty("Accept", "application/json")
            if (cfg.token.isNotEmpty()) setRequestProperty("X-Linren-Token", cfg.token)
            setRequestProperty("X-Linren-Session", cfg.sessionId)
            outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
        }
        try {
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
        } finally {
            runCatching { conn.disconnect() }
        }
    }
}

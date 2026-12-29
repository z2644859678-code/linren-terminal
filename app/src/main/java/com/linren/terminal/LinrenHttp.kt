package com.linren.terminal

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import org.json.JSONTokener
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** 原生界面直接访问本机 agent 的轻量 HTTP 助手（状态探测、工作区列表、模型列表）。 */
internal object LinrenHttp {

    private fun open(cfg: LinrenConfig, path: String, method: String): HttpURLConnection =
        (URL(cfg.origin + path).openConnection() as HttpURLConnection).apply {
            requestMethod = method
            connectTimeout = 8_000
            readTimeout = 15_000
            setRequestProperty("Accept", "application/json")
            if (cfg.token.isNotEmpty()) setRequestProperty("X-Linren-Token", cfg.token)
            setRequestProperty("X-Linren-Session", cfg.sessionId)
            if (method == "POST") {
                doOutput = true
                setRequestProperty("Content-Type", "application/json")
            }
        }

    private fun readBody(conn: HttpURLConnection): String {
        val code = conn.responseCode
        val stream = if (code in 200..299) conn.inputStream else conn.errorStream
        val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
        if (code !in 200..299) throw IOException(errorMessage(text, code))
        return text
    }

    private fun errorMessage(text: String, code: Int): String {
        val trimmed = text.trim()
        if (trimmed.isEmpty()) return "HTTP $code"
        val parsed = runCatching { JSONObject(trimmed) }.getOrNull()
        if (parsed != null) {
            val err = parsed.opt("error")
            if (err is JSONObject) {
                val m = err.optString("message")
                if (m.isNotBlank()) return m
            } else if (err != null && err.toString().isNotBlank() && err != JSONObject.NULL) {
                return err.toString()
            }
            val m = parsed.optString("message")
            if (m.isNotBlank()) return m
        }
        return trimmed.take(200)
    }

    suspend fun getJson(cfg: LinrenConfig, path: String): JSONObject = withContext(Dispatchers.IO) {
        val conn = open(cfg, path, "GET")
        try {
            JSONObject(readBody(conn))
        } finally {
            runCatching { conn.disconnect() }
        }
    }

    /** 应用层 POST（工作区导入等），返回 JSON。 */
    suspend fun postJson(
        cfg: LinrenConfig,
        path: String,
        body: JSONObject,
        readTimeoutMs: Int = 120_000,
    ): JSONObject = withContext(Dispatchers.IO) {
        val conn = (URL(cfg.origin + path).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 10_000
            readTimeout = readTimeoutMs
            doOutput = true
            setRequestProperty("Accept", "application/json")
            setRequestProperty("Content-Type", "application/json")
            if (cfg.token.isNotEmpty()) setRequestProperty("X-Linren-Token", cfg.token)
            setRequestProperty("X-Linren-Session", cfg.sessionId)
        }
        try {
            conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            JSONObject(readBody(conn))
        } finally {
            runCatching { conn.disconnect() }
        }
    }

    /** GET /v1/models 经本机代理拉取上游模型列表：X-Linren-Upstream 指定 Base，Authorization 带 Key。 */
    suspend fun fetchModels(cfg: LinrenConfig, baseUrl: String, apiKey: String): List<String> =
        withContext(Dispatchers.IO) {
            val conn = (URL(cfg.origin + "/v1/models").openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 10_000
                readTimeout = 20_000
                setRequestProperty("Accept", "application/json")
                if (cfg.token.isNotEmpty()) setRequestProperty("X-Linren-Token", cfg.token)
                setRequestProperty("X-Linren-Session", cfg.sessionId)
                val base = baseUrl.trim().trimEnd('/')
                if (base.startsWith("http://") || base.startsWith("https://")) {
                    setRequestProperty("X-Linren-Upstream", base)
                }
                if (apiKey.isNotBlank()) setRequestProperty("Authorization", "Bearer ${apiKey.trim()}")
            }
            try {
                val text = readBody(conn)
                parseModelIds(text)
            } finally {
                runCatching { conn.disconnect() }
            }
        }

    private fun parseModelIds(text: String): List<String> {
        val root = runCatching { JSONTokener(text).nextValue() }.getOrNull() ?: return emptyList()
        val arr: JSONArray = when (root) {
            is JSONArray -> root
            is JSONObject -> root.optJSONArray("data") ?: root.optJSONArray("models") ?: JSONArray()
            else -> JSONArray()
        }
        val out = ArrayList<String>()
        for (i in 0 until arr.length()) {
            val item = arr.opt(i)
            val id = when (item) {
                is String -> item
                is JSONObject -> item.optString("id").ifBlank { item.optString("name").ifBlank { item.optString("model") } }
                else -> ""
            }.trim()
            if (id.isNotEmpty() && id !in out) out.add(id)
        }
        return out
    }
}

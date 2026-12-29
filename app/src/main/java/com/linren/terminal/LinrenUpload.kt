package com.linren.terminal

import android.util.Base64
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.io.RandomAccessFile
import java.net.URLDecoder
import java.security.MessageDigest
import java.util.UUID

/** 待发送附件（已复制到应用缓存目录，脱离系统选择器的 content:// 生命周期）。 */
internal data class PendingAttachment(
    val id: String,
    val name: String,
    val size: Long,
    val file: File,
) {
    val isZip: Boolean get() = name.endsWith(".zip", ignoreCase = true) || name.endsWith(".lrplug", ignoreCase = true)
}

/** 已导入到会话工作区的附件条目，作为 /api/ai/chat 的 attachments 项传回后端。 */
internal data class UploadedAttachment(
    val name: String,
    val rel: String,
    val dest: String,
    val size: Long,
)

/**
 * 文件导入工作区的唯一入口：/api/workspace/import（≤480KB 单次）与
 * /api/workspace/import-chunk（分片，避开本机 agent 单请求 1MB 上限）。
 * 逻辑与 H5 linren-ops.js 的 importOneFile 对齐：原样落盘、不校验解压、sha256 前后一致。
 */
internal object LinrenUpload {
    private const val CHUNK = 480 * 1024
    const val MAX_BYTES = 100L * 1024 * 1024
    const val MAX_ATTACHMENTS = 8

    /** 同 H5 linrenSafeName：文件名最多解两次 URL 编码，去掉路径分隔符/控制字符。 */
    fun safeName(raw: String): String {
        var s = raw.trim()
        for (i in 0 until 2) {
            if (!Regex("%[0-9a-fA-F]{2}").containsMatchIn(s)) break
            val dec = runCatching { URLDecoder.decode(s, "UTF-8") }.getOrNull() ?: break
            if (dec == s) break
            s = dec
        }
        s = s.substringAfterLast('/').substringAfterLast('\\')
        s = s.replace(Regex("[\\u0000-\\u001f\\u007f]"), "").trim().trim('.')
        if (s.isEmpty()) s = "file"
        return s.take(120)
    }

    fun newId(): String = "att_" + System.currentTimeMillis().toString(36) + "_" + UUID.randomUUID().toString().take(6)

    suspend fun importFile(
        cfg: LinrenConfig,
        file: File,
        rawName: String,
        dest: String = "work",
        targetSid: String? = null,
        subdir: String = "",
    ): Result<UploadedAttachment> = withContext(Dispatchers.IO) {
        runCatching {
            if (!file.isFile) throw IllegalStateException("文件不可读")
            val size = file.length()
            if (size <= 0L) throw IllegalStateException("空文件不落盘")
            if (size > MAX_BYTES) throw IllegalStateException("文件超过 100MB 上限")
            val name = safeName(rawName)
            val sha = sha256(file)
            // 目标工作区：不填/与当前相同则落当前会话；不同则由后端写进目标会话的 work
            val tgt = targetSid?.trim().orEmpty().takeIf { it.isNotBlank() && it != cfg.sessionId }.orEmpty()
            val sub = subdir.trim().trim('/').replace(Regex("[/]+"), "/")
            val resp = if (size <= CHUNK) {
                val b64 = Base64.encodeToString(file.readBytes(), Base64.NO_WRAP)
                LinrenHttp.postJson(cfg, "/api/workspace/import", JSONObject().apply {
                    put("name", name)
                    put("contentB64", b64)
                    put("dest", dest)
                    put("sha256", sha)
                    if (tgt.isNotEmpty()) put("sessionId", tgt)
                    if (sub.isNotEmpty()) put("subdir", sub)
                })
            } else {
                uploadChunks(cfg, file, name, dest, size, sha, tgt, sub)
            }
            if (!resp.optBoolean("ok")) {
                throw IllegalStateException(resp.optString("error").ifBlank { "导入失败" })
            }
            val remoteSha = resp.optString("sha256")
            if (remoteSha.isNotBlank() && !remoteSha.equals(sha, ignoreCase = true)) {
                throw IllegalStateException("导入前后 sha256 不一致，已判定失败")
            }
            val rel = resp.optString("rel").ifBlank { name }
            UploadedAttachment(
                name = resp.optString("name").ifBlank { name },
                rel = rel,
                dest = dest,
                size = size,
            )
        }
    }

    private suspend fun uploadChunks(
        cfg: LinrenConfig,
        file: File,
        name: String,
        dest: String,
        size: Long,
        sha: String,
        targetSid: String = "",
        subdir: String = "",
    ): JSONObject {
        val total = ((size + CHUNK - 1) / CHUNK).toInt()
        val uploadId = "u" + System.currentTimeMillis().toString(36) +
            UUID.randomUUID().toString().replace("-", "").take(8)
        var last = JSONObject()
        RandomAccessFile(file, "r").use { raf ->
            val buf = ByteArray(CHUNK)
            for (i in 0 until total) {
                val start = i.toLong() * CHUNK
                val n = minOf(CHUNK.toLong(), size - start).toInt()
                raf.seek(start)
                raf.readFully(buf, 0, n)
                val b64 = Base64.encodeToString(if (n == CHUNK) buf else buf.copyOf(n), Base64.NO_WRAP)
                val resp = LinrenHttp.postJson(cfg, "/api/workspace/import-chunk", JSONObject().apply {
                    put("name", name)
                    put("uploadId", uploadId)
                    put("index", i)
                    put("total", total)
                    put("contentB64", b64)
                    put("dest", dest)
                    put("sha256", sha)
                    if (targetSid.isNotEmpty()) put("sessionId", targetSid)
                    if (subdir.isNotEmpty()) put("subdir", subdir)
                })
                if (!resp.optBoolean("ok")) {
                    throw IllegalStateException(resp.optString("error").ifBlank { "导入失败" })
                }
                last = resp
            }
        }
        return last
    }

    private fun sha256(file: File): String {
        val md = MessageDigest.getInstance("SHA-256")
        val buf = ByteArray(64 * 1024)
        file.inputStream().use { ins ->
            while (true) {
                val n = ins.read(buf)
                if (n <= 0) break
                md.update(buf, 0, n)
            }
        }
        return md.digest().joinToString("") { "%02x".format(it) }
    }
}

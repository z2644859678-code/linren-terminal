package dev.ai.elements.core.protocol.aisdk

import dev.ai.elements.core.http.BackendJson
import dev.ai.elements.core.http.SseEvent
import dev.ai.elements.core.http.str
import java.io.IOException
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

/** AI SDK 7 WebSocketChatTransport, “Wire protocol”. Never replay a send on disconnect. */
internal fun OkHttpClient.webSocketChunks(request: Request, payload: JsonObject, resume: Boolean = false): Flow<SseEvent> = callbackFlow {
    val id = UUID.randomUUID().toString()
    val ended = AtomicBoolean(false)
    val listener = object : WebSocketListener() {
        private var lastSequence = -1

        override fun onOpen(webSocket: WebSocket, response: Response) {
            val frame = buildJsonObject {
                put("type", if (resume) "resume" else "send")
                put("requestId", id)
                payload.forEach { (key, value) -> put(key, value) }
                put("headers", JsonObject(emptyMap()))
                put("body", JsonObject(emptyMap()))
            }
            if (!webSocket.send(frame.toString())) close(IOException("Unable to send chat request"))
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            try {
                val frame = BackendJson.parseToJsonElement(text).jsonObject
                if (frame.str("requestId") != id || ended.get()) return
                when (frame.str("type")) {
                    "start" -> Unit
                    "chunk" -> {
                        val sequence = requireNotNull(frame["sequence"]?.jsonPrimitive?.intOrNull)
                        require(sequence >= 0)
                        if (sequence <= lastSequence) return
                        require(sequence == lastSequence + 1) { "Missing WebSocket chat chunk" }
                        val chunk = requireNotNull(frame["chunk"]).jsonObject
                        if (trySend(SseEvent(null, chunk.toString())).isFailure) {
                            close(IOException("WebSocket chat consumer fell behind"))
                        }
                        lastSequence = sequence
                    }
                    "end", "no-active" -> {
                        ended.set(true)
                        close()
                    }
                    "error" -> close(IOException(frame.str("errorText") ?: "Chat request failed"))
                    else -> close(IOException("Unknown WebSocket chat frame"))
                }
            } catch (e: IllegalArgumentException) {
                close(IOException("Invalid WebSocket chat response", e))
            }
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            close(t)
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            if (!ended.get()) close(IOException("WebSocket closed before end of chat response ($code)"))
            webSocket.close(code, null)
        }
    }
    val socket = newWebSocket(request, listener)
    awaitClose {
        if (!ended.get()) socket.send(buildJsonObject { put("type", "abort"); put("requestId", id) }.toString())
        socket.close(1000, null)
    }
}

package org.nigredo.aix

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.concurrent.thread
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

const val RATE = 16000

/** Raw 16 kHz mono s16le capture. Chunks are delivered on a background thread. */
class PcmRecorder {
    @Volatile private var running = false
    private var t: Thread? = null

    @SuppressLint("MissingPermission") // checked by the caller
    fun start(onChunk: (ByteArray) -> Unit) {
        val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val rec = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(min, 3200) * 2)
        running = true
        rec.startRecording()
        t = thread(name = "aix-mic") {
            val buf = ByteArray(1280) // 40 ms
            try {
                while (running) {
                    val n = rec.read(buf, 0, buf.size)
                    if (n > 0) onChunk(buf.copyOf(n))
                }
            } finally {
                rec.stop()
                rec.release()
            }
        }
    }

    fun stop() {
        running = false
        t?.join(500)
    }
}

fun wav(pcm: ByteArray): ByteArray {
    val out = ByteArrayOutputStream()
    val h = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN)
    h.put("RIFF".toByteArray()).putInt(36 + pcm.size).put("WAVE".toByteArray())
    h.put("fmt ".toByteArray()).putInt(16).putShort(1).putShort(1).putInt(RATE).putInt(RATE * 2).putShort(2).putShort(16)
    h.put("data".toByteArray()).putInt(pcm.size)
    out.write(h.array())
    out.write(pcm)
    return out.toByteArray()
}

/**
 * Dictation into the agent's own /voice: phone mic → aixd → PipeWire virtual mic,
 * while aixd holds the CLI's push-to-talk key. The words the CLI types into its own
 * prompt box are streamed back live through [onText].
 */
class CliVoice(private val api: Api, private val pane: String, private val onText: (String) -> Unit) {
    private var ws: WebSocket? = null
    private val ready = CompletableDeferred<String?>()
    private val done = CompletableDeferred<String>()
    private val rec = PcmRecorder()

    private fun field(text: String, name: String): String? =
        try { json.parseToJsonElement(text).jsonObject[name]?.jsonPrimitive?.contentOrNull } catch (_: Exception) { null }

    /** returns null on success, else an error message */
    suspend fun begin(): String? {
        val req = Request.Builder().url(api.wsUrl("/api/voice/$pane")).build()
        ws = api.http.newWebSocket(req, object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                when (field(text, "t")) {
                    "ready" -> ready.complete(null)
                    "error" -> ready.complete(field(text, "message") ?: "voice error")
                    "partial" -> field(text, "text")?.takeIf { it.isNotBlank() }?.let(onText)
                    "done" -> done.complete(field(text, "text") ?: "")
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                ready.complete(t.message ?: "connection failed"); done.complete("")
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                done.complete("")
            }
        })
        val err = withTimeoutOrNull(5000) { ready.await() } ?: if (ready.isCompleted) null else "voice: no answer from laptop"
        if (err != null) {
            ws?.cancel(); return err
        }
        rec.start { chunk -> ws?.send(chunk.toByteString()) }
        return null
    }

    /** stops recording and waits for the CLI's final transcription (what's in its prompt box) */
    suspend fun end(): String {
        rec.stop()
        ws?.send("{\"op\":\"stop\"}")
        val text = withTimeoutOrNull(15000) { done.await() } ?: ""
        ws?.close(1000, null)
        return text
    }

    /** drop everything now: used when the screen goes away mid-dictation */
    fun abort() {
        rec.stop()
        ws?.cancel()
    }
}

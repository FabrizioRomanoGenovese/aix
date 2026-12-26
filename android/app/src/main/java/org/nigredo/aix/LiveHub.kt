package org.nigredo.aix

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.decodeFromJsonElement
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.util.concurrent.ConcurrentHashMap

/**
 * The single push channel to aixd (/api/ws): live sessions, attention events and the
 * transcript events of the sessions currently being looked at. Reconnects forever and
 * resyncs watched transcripts with `since`.
 */
class LiveHub(private val api: Api, private val prefs: Prefs) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var ws: WebSocket? = null
    private var loop: Job? = null
    private val watched = ConcurrentHashMap<String, Int>() // "agent/sid" -> refcount

    val connected = MutableStateFlow(false)
    val lastError = MutableStateFlow<String?>(null)
    val live = MutableStateFlow<List<LiveSession>>(emptyList())
    val usage = MutableStateFlow<Usage?>(null)
    private val _attention = MutableSharedFlow<LiveSession>(extraBufferCapacity = 32)
    val attention: SharedFlow<LiveSession> = _attention
    private val transcripts = ConcurrentHashMap<String, MutableStateFlow<List<Ev>>>()

    // Mirror of each watched pane's real prompt box. Value: null = not received yet,
    // Box(null) = this agent's box isn't recognizable (use plain send), Box(text) = synced.
    data class Box(val text: String?, val mode: String? = null, val effort: String? = null)
    private val boxes = ConcurrentHashMap<String, MutableStateFlow<Box?>>()
    private val boxWatched = ConcurrentHashMap<String, Int>()
    val boxErrors = MutableSharedFlow<String>(extraBufferCapacity = 8)

    fun box(pane: String): StateFlow<Box?> = boxes.getOrPut(pane) { MutableStateFlow(null) }

    fun watchBox(pane: String) {
        val n = boxWatched.merge(pane, 1, Int::plus) ?: 1
        if (n == 1) ws?.send(boxMsg(pane, true))
    }

    fun unwatchBox(pane: String) {
        val n = boxWatched.computeIfPresent(pane) { _, v -> if (v <= 1) null else v - 1 }
        if (n == null) ws?.send(boxMsg(pane, false))
    }

    private fun boxMsg(pane: String, on: Boolean) =
        buildJsonObject { put("op", "box"); put("pane", pane); put("on", on) }.toString()

    /** make the agent's prompt box contain exactly [text] */
    fun typeInto(pane: String, text: String): Boolean =
        ws?.send(buildJsonObject { put("op", "type"); put("pane", pane); put("text", text) }.toString()) ?: false

    /** press Enter in the agent (ordered after any pending typeInto) */
    fun submit(pane: String): Boolean =
        ws?.send(buildJsonObject { put("op", "submit"); put("pane", pane) }.toString()) ?: false

    /** cycle the agent's permission mode (shift+tab) until it is [mode] */
    fun setMode(pane: String, mode: String): Boolean =
        ws?.send(buildJsonObject { put("op", "mode"); put("pane", pane); put("mode", mode) }.toString()) ?: false

    /** `/effort <level>`, keeping whatever is typed in the box */
    fun setEffort(pane: String, level: String): Boolean =
        ws?.send(buildJsonObject { put("op", "effort"); put("pane", pane); put("level", level) }.toString()) ?: false

    /** ask aixd to re-fetch plan usage now (it rate-limits to once a minute); arrives as "usage" */
    fun refreshUsage(): Boolean = ws?.send(buildJsonObject { put("op", "usage") }.toString()) ?: false

    fun events(agent: String, sid: String): StateFlow<List<Ev>> = transcripts.getOrPut("$agent/$sid") { MutableStateFlow(emptyList()) }

    fun start() {
        if (loop?.isActive == true) return
        loop = scope.launch {
            var backoff = 500L
            while (true) {
                if (!prefs.paired) { delay(1000); continue }
                val closed = kotlinx.coroutines.CompletableDeferred<Unit>()
                val req = Request.Builder().url(api.wsUrl("/api/ws")).build()
                ws = api.http.newWebSocket(req, object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) {
                        connected.value = true
                        lastError.value = null
                        backoff = 500L
                        watched.keys.forEach { sendWatch(webSocket, it) }
                        boxWatched.keys.forEach { webSocket.send(boxMsg(it, true)) }
                    }

                    override fun onMessage(webSocket: WebSocket, text: String) = handle(text)

                    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                        closed.complete(Unit)
                    }

                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                        lastError.value = response?.let { "HTTP ${it.code}" } ?: t.message
                        closed.complete(Unit)
                    }
                })
                closed.await()
                connected.value = false
                delay(backoff)
                backoff = (backoff * 2).coerceAtMost(10_000L)
            }
        }
    }

    fun reconnect() {
        ws?.cancel()
    }

    fun watch(agent: String, sid: String) {
        val key = "$agent/$sid"
        val n = watched.merge(key, 1, Int::plus) ?: 1
        if (n == 1) ws?.let { sendWatch(it, key) }
    }

    fun unwatch(agent: String, sid: String) {
        val key = "$agent/$sid"
        val n = watched.computeIfPresent(key) { _, v -> if (v <= 1) null else v - 1 }
        if (n == null) ws?.send(buildJsonObject { put("op", "unwatch"); put("agent", agent); put("sid", sid) }.toString())
    }

    private fun sendWatch(w: WebSocket, key: String) {
        val (agent, sid) = key.split("/", limit = 2)
        w.send(buildJsonObject { put("op", "watch"); put("agent", agent); put("sid", sid); put("since", 0) }.toString())
    }

    private fun handle(text: String) {
        val o: JsonObject = try { json.parseToJsonElement(text).jsonObject } catch (_: Exception) { return }
        when (o["t"]?.jsonPrimitive?.contentOrNull) {
            "live" -> live.value = json.decodeFromJsonElement(o["sessions"]!!)
            "usage" -> usage.value = json.decodeFromJsonElement<Usage>(o)
            "attention" -> {
                val s: LiveSession = json.decodeFromJsonElement(o["session"]!!)
                live.value = live.value.map { if (it.pane_id == s.pane_id) s else it }
                _attention.tryEmit(s)
            }
            "box" -> {
                val pane = o["pane"]?.jsonPrimitive?.contentOrNull ?: return
                val t = o["text"]?.let { if (it is kotlinx.serialization.json.JsonNull) null else it.jsonPrimitive.contentOrNull }
                val mode = o["mode"]?.let { if (it is kotlinx.serialization.json.JsonNull) null else it.jsonPrimitive.contentOrNull }
                val effort = o["effort"]?.let { if (it is kotlinx.serialization.json.JsonNull) null else it.jsonPrimitive.contentOrNull }
                boxes.getOrPut(pane) { MutableStateFlow(null) }.value = Box(t, mode, effort)
            }
            "error" -> o["message"]?.jsonPrimitive?.contentOrNull?.let { boxErrors.tryEmit(it) }
            "history", "events" -> {
                val agent = o["agent"]?.jsonPrimitive?.contentOrNull ?: return
                val sid = o["sid"]?.jsonPrimitive?.contentOrNull ?: return
                val evs: List<Ev> = json.decodeFromJsonElement(o["events"]!!)
                val flow = transcripts.getOrPut("$agent/$sid") { MutableStateFlow(emptyList()) }
                if (o["t"]?.jsonPrimitive?.contentOrNull == "history") {
                    flow.value = evs // full replay on every (re)connect: robust to daemon restarts
                } else {
                    val lastSeq = flow.value.lastOrNull()?.seq ?: 0
                    flow.value = flow.value + evs.filter { it.seq > lastSeq }
                }
            }
        }
    }
}

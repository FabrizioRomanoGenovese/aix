package org.nigredo.aix.ui

import android.annotation.SuppressLint
import android.os.Handler
import android.os.Looper
import android.util.Base64
import android.view.inputmethod.InputMethodManager
import android.webkit.JavascriptInterface
import android.webkit.WebView
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.FitScreen
import androidx.compose.material.icons.filled.Keyboard
import androidx.compose.material.icons.filled.TextDecrease
import androidx.compose.material.icons.filled.TextIncrease
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.nigredo.aix.AixApp
import org.nigredo.aix.json
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.io.ByteArrayOutputStream

/** Bridges the xterm.js page and the daemon's /api/term websocket. */
private class TermLink(private val pane: String, private val web: WebView, private val status: (String) -> Unit) {
    private val api = AixApp.instance.api
    private var ws: WebSocket? = null
    private val main = Handler(Looper.getMainLooper())
    private val pending = ByteArrayOutputStream()
    private var flushQueued = false
    @Volatile private var closed = false
    // the page's JS functions exist only once it has booted: hold data until then
    @Volatile private var pageReady = false
    @Volatile private var lastSize: Pair<Int, Int>? = null

    /** Called by the page (main thread) once xterm is set up. */
    fun pageReady() {
        pageReady = true
        lastSize?.let { (c, r) -> web.evaluateJavascript("aixSize($c,$r)", null) }
        scheduleFlush()
    }

    fun connect() {
        ws?.cancel()
        val req = Request.Builder().url(api.wsUrl("/api/term/$pane")).build()
        ws = api.http.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                status("")
                main.post { debug("open: view ${web.width}x${web.height} pageReady=$pageReady") }
            }
            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                synchronized(pending) { pending.write(bytes.toByteArray()) }
                scheduleFlush()
            }
            override fun onMessage(webSocket: WebSocket, text: String) {
                val m = try { json.parseToJsonElement(text).jsonObject } catch (_: Exception) { return }
                when (m["t"]?.jsonPrimitive?.contentOrNull) {
                    "closed" -> status("pane closed")
                    "size" -> {
                        val c = m["cols"]?.jsonPrimitive?.intOrNull ?: return
                        val r = m["rows"]?.jsonPrimitive?.intOrNull ?: return
                        lastSize = c to r
                        main.post { if (pageReady) web.evaluateJavascript("aixSize($c,$r)", null) }
                    }
                }
            }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (!closed) {
                    status("reconnecting… (${t.message})")
                    main.postDelayed({ if (!closed) connect() }, 1500)
                }
            }
        })
    }

    // coalesce frames into one JS call per animation frame-ish
    private fun scheduleFlush() {
        synchronized(pending) {
            if (!pageReady || flushQueued) return
            flushQueued = true
        }
        main.postDelayed({
            val data = synchronized(pending) { flushQueued = false; pending.toByteArray().also { pending.reset() } }
            if (data.isNotEmpty()) web.evaluateJavascript("aixWrite('${Base64.encodeToString(data, Base64.NO_WRAP)}')", null)
        }, 8)
    }

    fun input(data: String) {
        ws?.send(buildJsonObject { put("op", "input"); put("data", data) }.toString())
    }


    fun debug(msg: String) {
        ws?.send(buildJsonObject { put("op", "debug"); put("msg", msg.take(1000)) }.toString())
    }

    fun close() {
        closed = true
        ws?.close(1000, null)
    }
}

/** JS-facing object: method names must match index.html (Aix.input / Aix.resize / Aix.ready). */
private class JsBridge(private val link: () -> TermLink?, private val ctrlOff: () -> Unit) {
    @JavascriptInterface fun ctrlUsed() { Handler(Looper.getMainLooper()).post { ctrlOff() } }
    @JavascriptInterface fun ready(cols: Int, rows: Int) { link()?.let { l -> Handler(Looper.getMainLooper()).post { l.pageReady() } } }
    @JavascriptInterface fun input(data: String) { link()?.input(data) }
    @JavascriptInterface fun debug(msg: String) { link()?.debug(msg) }
}

@SuppressLint("SetJavaScriptEnabled")
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TerminalScreen(pane: String, back: () -> Unit) {
    val ctx = LocalContext.current
    var status by remember { mutableStateOf("connecting…") }
    var ctrl by remember { mutableStateOf(false) }
    val holder = remember { arrayOfNulls<TermLink>(1) }
    val web = remember {
        WebView(ctx).apply {
            // AndroidView's default is wrap_content: the page then gets a 0px-high viewport, and
            // xterm stops rendering a terminal it thinks is invisible (the blank screen)
            layoutParams = android.view.ViewGroup.LayoutParams(
                android.view.ViewGroup.LayoutParams.MATCH_PARENT, android.view.ViewGroup.LayoutParams.MATCH_PARENT,
            )
            settings.javaScriptEnabled = true
            settings.allowFileAccess = false
            settings.domStorageEnabled = false
            settings.textZoom = 100 // the phone's font scaling would break the fit-to-width maths
            settings.minimumFontSize = 1
            settings.minimumLogicalFontSize = 1
            webChromeClient = object : android.webkit.WebChromeClient() {
                override fun onConsoleMessage(m: android.webkit.ConsoleMessage): Boolean {
                    if (m.messageLevel() == android.webkit.ConsoleMessage.MessageLevel.ERROR) holder[0]?.debug("console: ${m.message()} @${m.lineNumber()}")
                    return true
                }
            }
            addJavascriptInterface(JsBridge({ holder[0] }, { ctrl = false }), "Aix")
        }
    }
    DisposableEffect(pane) {
        holder[0] = TermLink(pane, web) { s -> status = s }.also { it.connect() }
        val pal = Pal.current
        fun q(c: String) = android.net.Uri.encode(c)
        web.setBackgroundColor(android.graphics.Color.parseColor(pal.bg))
        web.loadUrl("file:///android_asset/term/index.html?bg=${q(pal.bg)}&fg=${q(pal.text)}&cur=${q(pal.accent)}&sel=${q(pal.selection)}")
        AixApp.instance.viewingPane = pane
        onDispose {
            holder[0]?.close()
            web.destroy()
            if (AixApp.instance.viewingPane == pane) AixApp.instance.viewingPane = null
        }
    }

    fun send(s: String) {
        val l = holder[0] ?: return
        if (ctrl && s.length == 1 && s[0].isLetter()) {
            l.input(((s[0].uppercaseChar().code - 64).toChar()).toString())
            ctrl = false; web.evaluateJavascript("aixCtrl(false)", null)
        } else l.input(s)
    }

    Scaffold(topBar = {
        TopAppBar(
            title = { Text(if (status.isBlank()) "Terminal · $pane" else status) },
            navigationIcon = { IconButton(onClick = back) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "back") } },
            actions = {
                IconButton(onClick = { web.evaluateJavascript("aixZoom(-1)", null) }) { Icon(Icons.Default.TextDecrease, "smaller") }
                IconButton(onClick = { web.evaluateJavascript("aixZoom(1)", null) }) { Icon(Icons.Default.TextIncrease, "bigger") }
                IconButton(onClick = { web.evaluateJavascript("aixZoom(0)", null) }) { Icon(Icons.Default.FitScreen, "fit width") }
                IconButton(onClick = {
                    web.requestFocus()
                    web.evaluateJavascript("aixFocus()") {
                        // and ask for it ourselves: the IME stays down if the WebView thinks it already has it
                        ctx.getSystemService(InputMethodManager::class.java)?.showSoftInput(web, InputMethodManager.SHOW_IMPLICIT)
                    }
                }) { Icon(Icons.Default.Keyboard, "keyboard") }
            },
        )
    }) { pad ->
        Column(Modifier.fillMaxSize().padding(top = pad.calculateTopPadding()).windowInsetsPadding(WindowInsets.ime.union(WindowInsets.navigationBars).only(WindowInsetsSides.Bottom))) {
            AndroidView({ web }, Modifier.weight(1f).fillMaxWidth())
            Surface(tonalElevation = 3.dp) {
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(6.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    val keys = listOf(
                        "Esc" to "\u001b", "Tab" to "\t", "↑" to "\u001b[A", "↓" to "\u001b[B", "←" to "\u001b[D", "→" to "\u001b[C",
                        "⏎" to "\r", "^C" to "\u0003", "^D" to "\u0004", "PgUp" to "\u001b[5~", "PgDn" to "\u001b[6~", "/" to "/",
                    )
                    FilledTonalButton(onClick = { ctrl = !ctrl; web.evaluateJavascript("aixCtrl($ctrl)", null) }) { Text(if (ctrl) "CTRL•" else "Ctrl") }
                    keys.forEach { (label, seq) -> FilledTonalButton(onClick = { send(seq) }) { Text(label) } }
                }
            }
        }
    }
}

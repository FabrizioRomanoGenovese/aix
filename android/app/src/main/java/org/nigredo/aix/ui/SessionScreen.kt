package org.nigredo.aix.ui

import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.platform.LocalClipboardManager
import android.content.Intent
import android.Manifest
import android.content.pm.PackageManager
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material3.SmallFloatingActionButton
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalHapticFeedback
import kotlinx.coroutines.Job
import org.nigredo.aix.Api
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.AttachFile
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Error
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.filled.Terminal
import androidx.compose.material.icons.filled.ArrowDropDown
import org.nigredo.aix.AgentInfo
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import coil.compose.AsyncImage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.nigredo.aix.AixApp
import org.nigredo.aix.ApiError
import org.nigredo.aix.CliVoice
import org.nigredo.aix.Ev
import org.nigredo.aix.Info
import org.nigredo.aix.LiveSession
import org.nigredo.aix.Login
import org.nigredo.aix.Step
import org.nigredo.aix.PcmRecorder
import org.nigredo.aix.SlashCmd
import org.nigredo.aix.agentLabel
import org.nigredo.aix.wav
import java.io.ByteArrayOutputStream

/** A rendered row: a message, or a tool call merged with its result. */
private sealed class Row_ {
    data class Msg(val e: Ev) : Row_()
    data class Tool(val call: Ev, val result: Ev?, val images: List<Ev>) : Row_()
}

private fun rows(evs: List<Ev>): List<Row_> {
    val out = mutableListOf<Row_>()
    val byId = HashMap<String, Int>()
    var lastTool = -1
    for (e in evs) {
        when (e.k) {
            "title" -> {}
            "tool_call" -> {
                out += Row_.Tool(e, null, emptyList()); lastTool = out.size - 1
                e.id?.let { byId[it] = lastTool }
            }
            "tool_result" -> {
                val idx = e.id?.let { byId[it] } ?: lastTool
                val t = out.getOrNull(idx) as? Row_.Tool
                if (t != null && t.result == null) out[idx] = t.copy(result = e) else out += Row_.Msg(e)
            }
            "image" -> {
                val idx = if (e.from == "tool") (e.id?.let { byId[it] } ?: lastTool) else -1
                val t = out.getOrNull(idx) as? Row_.Tool
                if (t != null) out[idx] = t.copy(images = t.images + e) else out += Row_.Msg(e)
            }
            else -> out += Row_.Msg(e)
        }
    }
    return out
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SessionScreen(pane0: String?, agent0: String?, sid0: String?, back: () -> Unit, terminal: (String) -> Unit) {
    val app = AixApp.instance
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val live by app.hub.live.collectAsState()
    var pane by remember { mutableStateOf(pane0) }
    val session: LiveSession? = live.firstOrNull { it.pane_id == pane }
        ?: live.firstOrNull { agent0 != null && sid0 != null && it.agent == agent0 && it.sid == sid0 }
    LaunchedEffect(session?.pane_id) { if (session != null) pane = session.pane_id }
    val agent = session?.agent ?: agent0
    // a live pane's own id wins, even when it has none (agy right after /clear: a new, empty conversation)
    val sid = if (session != null) session.sid else sid0
    var info by remember { mutableStateOf<Info?>(null) }
    var toast by remember { mutableStateOf<String?>(null) }
    var zoom by remember { mutableStateOf<String?>(null) }
    var conflict by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(Unit) { try { info = app.api.info() } catch (_: Exception) {} }
    DisposableEffect(pane) {
        app.viewingPane = pane
        onDispose { if (app.viewingPane == pane) app.viewingPane = null }
    }
    if (agent != null && sid != null) {
        DisposableEffect(agent, sid) {
            app.hub.watch(agent, sid)
            onDispose { app.hub.unwatch(agent, sid) }
        }
    }
    val evs by (if (agent != null && sid != null) app.hub.events(agent, sid) else kotlinx.coroutines.flow.MutableStateFlow(emptyList())).collectAsState()
    val list = remember(evs) { rows(evs) }
    val title = evs.lastOrNull { it.k == "title" }?.text ?: session?.title ?: agentLabel(agent)
    val listState = rememberLazyListState()
    // follow = keep pinned to the newest message; off while the user is reading further up
    var follow by remember(agent, sid) { mutableStateOf(true) }
    suspend fun toEnd() {
        if (list.isEmpty()) return
        listState.scrollToItem(list.size - 1)
        listState.scrollBy(1_000_000f) // the last item may be taller than the screen
    }
    LaunchedEffect(list.size) { if (follow) toEnd() }
    LaunchedEffect(listState.isScrollInProgress) {
        if (!listState.isScrollInProgress && list.isNotEmpty()) follow = !listState.canScrollForward
    }

    fun act(block: suspend () -> Unit) = scope.launch {
        try { block() } catch (e: ApiError) { if (e.status == 409 && e.message.contains("resume anyway")) conflict = e.message else toast = e.message } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { toast = e.message }
    }

    fun resume(force: Boolean) = act {
        val s = app.api.resume(agent!!, sid!!, force)
        pane = s.pane_id
    }

    var menu by remember { mutableStateOf(false) }
    var peek by remember(pane) { mutableStateOf(false) }
    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.titleMedium)
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            StatusDot(session?.status ?: "offline")
                            Text(
                                "  ${agentLabel(agent)} · ${session?.status ?: "not running"} · ${(session?.cwd ?: "").substringAfterLast('/')}",
                                style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1,
                            )
                        }
                    }
                },
                navigationIcon = { IconButton(onClick = back) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "back") } },
                actions = {
                    if (session != null) IconButton(onClick = { terminal(session.pane_id) }) { Icon(Icons.Default.Terminal, "terminal") }
                    IconButton(onClick = { menu = true }) { Icon(Icons.Default.MoreVert, "more") }
                    DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                        if (session != null) {
                            DropdownMenuItem(text = { Text(if (peek) "Hide screen" else "Show screen") }, onClick = { menu = false; peek = !peek })
                            DropdownMenuItem(text = { Text("Send Esc (interrupt)") }, onClick = { menu = false; act { app.api.keys(session.pane_id, listOf("esc")) } })
                            DropdownMenuItem(text = { Text("Send Ctrl-C") }, onClick = { menu = false; act { app.api.keys(session.pane_id, listOf("ctrl+c")) } })
                            DropdownMenuItem(text = { Text("Close pane", color = Red) }, onClick = { menu = false; act { app.api.close(session.pane_id); back() } })
                        } else if (agent != null && sid != null) {
                            DropdownMenuItem(text = { Text("Resume on laptop") }, onClick = { menu = false; resume(false) })
                        }
                    }
                },
            )
        },
    ) { pad ->
        Column(Modifier.fillMaxSize().padding(top = pad.calculateTopPadding()).windowInsetsPadding(WindowInsets.ime.union(WindowInsets.navigationBars).only(WindowInsetsSides.Bottom))) {
            session?.ctx?.let { ContextBar(it, Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 2.dp)) }
            Box(Modifier.weight(1f).fillMaxWidth()) {
            LazyColumn(
                Modifier.fillMaxSize(),
                state = listState,
                contentPadding = androidx.compose.foundation.layout.PaddingValues(12.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (sid == null) {
                    item {
                        Text(
                            "New conversation. It shows here once the agent writes its first message; the terminal view works already.",
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                items(list) { r ->
                    when (r) {
                        is Row_.Msg -> MessageRow(r.e) { zoom = it }
                        is Row_.Tool -> ToolRow(r) { zoom = it }
                    }
                }
            }
            if (!follow && list.isNotEmpty()) {
                SmallFloatingActionButton(
                    onClick = { follow = true; scope.launch { toEnd() } },
                    modifier = Modifier.align(Alignment.BottomEnd).padding(12.dp),
                ) { Icon(Icons.Default.KeyboardArrowDown, "jump to latest") }
            }
            }
            if (peek && session != null) {
                ScreenPeek(session.pane_id, onClose = { peek = false }, onError = { toast = it })
            }
            if (session != null) {
                val plan = remember(evs) { evs.lastOrNull { it.plan != null }?.plan }
                if (plan != null && plan.any { it.status != "done" }) PlanCard(plan)
            }
            if (session?.login != null) {
                LoginCard(session, session.login, onSubmit = { c -> act { app.api.login(session.pane_id, c) } }, onTerminal = { terminal(session.pane_id) })
            } else if (session?.status == "blocked") {
                ChoiceCard(
                    session,
                    onChoose = { i -> act { app.api.choose(session.pane_id, i) } },
                    onAnswer = { t -> act { app.api.answer(session.pane_id, t) } },
                    onTerminal = { terminal(session.pane_id) },
                )
            }
            if (session != null) {
                Composer(session, info, onError = { toast = it }, onSlash = { peek = true })
            } else if (agent != null && sid != null) {
                Surface(tonalElevation = 3.dp) {
                    Button(onClick = { resume(false) }, modifier = Modifier.fillMaxWidth().padding(12.dp)) {
                        Text("Resume this ${agentLabel(agent)} session")
                    }
                }
            }
        }
    }

    toast?.let { t ->
        AlertDialog(onDismissRequest = { toast = null }, confirmButton = { TextButton(onClick = { toast = null }) { Text("OK") } }, text = { Text(t) })
    }
    conflict?.let { msg ->
        AlertDialog(
            onDismissRequest = { conflict = null },
            title = { Text("Session looks busy") },
            text = { Text(msg) },
            confirmButton = { TextButton(onClick = { conflict = null; resume(true) }) { Text("Resume anyway") } },
            dismissButton = { TextButton(onClick = { conflict = null }) { Text("Cancel") } },
        )
    }
    zoom?.let { url -> ZoomImage(app.api.abs(url)) { zoom = null } }
}

@Composable
private fun MessageRow(e: Ev, onImage: (String) -> Unit) {
    when (e.k) {
        "user" -> Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
            Surface(
                color = MaterialTheme.colorScheme.primary.copy(alpha = 0.18f), shape = RoundedCornerShape(14.dp),
                modifier = Modifier.widthIn(max = 320.dp),
            ) { Text(e.text.orEmpty(), modifier = Modifier.padding(10.dp), style = MaterialTheme.typography.bodyMedium) }
        }
        "command" -> Text(e.text.orEmpty(), fontFamily = Mono, color = Accent, fontSize = 13.sp)
        "command_output" -> Text(
            e.text.orEmpty(), fontFamily = Mono, fontSize = 11.sp, lineHeight = 14.sp,
            modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(6.dp)).background(MaterialTheme.colorScheme.surfaceVariant)
                .horizontalScroll(rememberScrollState()).padding(8.dp),
            softWrap = false,
        )
        "assistant" -> Markdown(e.text.orEmpty())
        "thinking" -> Collapsible("thinking", e.text.orEmpty(), italic = true)
        // the CLI compacted the conversation: one quiet line, the summary folded under it
        "compact" -> Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            val c = MaterialTheme.colorScheme.outline.copy(alpha = 0.5f)
            HorizontalDivider(Modifier.weight(1f), color = c)
            Text(e.text ?: "Conversation compacted", fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(horizontal = 8.dp))
            HorizontalDivider(Modifier.weight(1f), color = c)
        }
        "compact_summary" -> Collapsible("summary of the earlier conversation", e.text.orEmpty(), preview = false)
        "turn_end" -> HorizontalDivider(Modifier.padding(vertical = 4.dp), color = MaterialTheme.colorScheme.outline.copy(alpha = 0.4f))
        "image" -> e.img?.let { Thumb(it.url, onImage) }
        "tool_result" -> Collapsible(if (e.ok == false) "error" else "output", e.text.orEmpty(), mono = true)
        else -> {}
    }
}

@Composable
private fun ToolRow(r: Row_.Tool, onImage: (String) -> Unit) {
    val doc = r.call.doc
    // a plan (plan-mode draft or ExitPlanMode) is meant to be read: open it from the start
    val isPlan = doc != null && (r.call.name.equals("ExitPlanMode", true) || r.call.input.orEmpty().contains("/.claude/plans/"))
    var open by remember { mutableStateOf(isPlan) }
    Card(
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f)),
        modifier = Modifier.fillMaxWidth().animateContentSize().clickable { open = !open },
    ) {
        Column(Modifier.padding(horizontal = 10.dp, vertical = 8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                when (r.result?.ok) {
                    true -> Icon(Icons.Default.CheckCircle, null, tint = Green, modifier = Modifier.size(14.dp))
                    false -> Icon(Icons.Default.Error, null, tint = Red, modifier = Modifier.size(14.dp))
                    null -> Box(Modifier.size(10.dp).clip(CircleShape).background(Amber))
                }
                Spacer(Modifier.width(6.dp))
                Text(r.call.name.orEmpty(), fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                Spacer(Modifier.width(8.dp))
                Text(
                    if (doc != null) docLabel(r.call.input, doc, isPlan) else r.call.input.orEmpty(),
                    fontFamily = if (doc != null) null else Mono, fontSize = 12.sp, maxLines = if (open && doc == null) 20 else 1,
                    overflow = TextOverflow.Ellipsis, color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            r.images.forEach { im -> im.img?.let { Thumb(it.url, onImage) } }
            if (open) {
                doc?.let { DocBody(it) }
                r.call.diff?.let { Diff(it) }
                r.result?.text?.takeIf { it.isNotBlank() }?.let {
                    Text(
                        it, fontFamily = Mono, fontSize = 11.sp, lineHeight = 14.sp,
                        modifier = Modifier.padding(top = 6.dp).horizontalScroll(rememberScrollState()),
                    )
                }
            } else if (doc != null) {
                Text("tap to read", fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            } else if (r.call.diff != null) {
                Text("tap to see the change", fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

/** "plan · <its first heading>" for a plan, else the file's name. */
private fun docLabel(input: String?, doc: String, isPlan: Boolean): String {
    val heading = doc.lineSequence().map { it.trim() }.firstOrNull { it.startsWith("#") }?.trimStart('#')?.trim()
    val file = input.orEmpty().substringAfterLast('/')
    return if (isPlan) "plan" + (heading?.let { " · $it" } ?: "") else file.ifBlank { heading.orEmpty() }
}

/** Markdown written by the agent (a .md file or a plan), rendered and wrapped. */
@Composable
private fun DocBody(d: String) {
    Box(Modifier.padding(top = 6.dp).fillMaxWidth().clip(RoundedCornerShape(6.dp)).background(MaterialTheme.colorScheme.surface.copy(alpha = 0.7f)).padding(10.dp)) {
        Markdown(d)
    }
}

@Composable
private fun Diff(d: String) {
    Column(Modifier.padding(top = 6.dp).clip(RoundedCornerShape(6.dp)).background(Color(0x22000000)).horizontalScroll(rememberScrollState()).padding(6.dp)) {
        d.lines().take(400).forEach { l ->
            val c = when {
                l.startsWith("+") -> Green
                l.startsWith("-") -> Red
                else -> MaterialTheme.colorScheme.onSurfaceVariant
            }
            Text(l, fontFamily = Mono, fontSize = 11.sp, lineHeight = 14.sp, color = c, softWrap = false)
        }
    }
}

@Composable
private fun Collapsible(label: String, body: String, italic: Boolean = false, mono: Boolean = false, preview: Boolean = true) {
    var open by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth().animateContentSize().clickable { open = !open }) {
        Text(
            (if (open) "▾ " else "▸ ") + label + if (!open && preview) "  " + body.lineSequence().firstOrNull().orEmpty().take(80) else "",
            fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis,
            fontStyle = if (italic) androidx.compose.ui.text.font.FontStyle.Italic else null,
        )
        if (open) Text(body, fontSize = 12.sp, fontFamily = if (mono) Mono else null, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
private fun Thumb(url: String, onImage: (String) -> Unit) {
    AsyncImage(
        model = AixApp.instance.api.abs(url), contentDescription = "image from the agent", contentScale = ContentScale.Fit,
        modifier = Modifier.padding(top = 6.dp).heightIn(min = 48.dp, max = 260.dp).clip(RoundedCornerShape(8.dp)).clickable { onImage(url) },
    )
}

@Composable
private fun ZoomImage(url: String, close: () -> Unit) {
    var scale by remember { mutableFloatStateOf(1f) }
    var ox by remember { mutableFloatStateOf(0f) }
    var oy by remember { mutableFloatStateOf(0f) }
    Dialog(onDismissRequest = close, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Box(
            Modifier.fillMaxSize().background(Color.Black)
                .pointerInput(Unit) {
                    detectTransformGestures { _, pan, z, _ -> scale = (scale * z).coerceIn(1f, 8f); ox += pan.x; oy += pan.y }
                }
                .pointerInput(Unit) { detectTapGestures(onDoubleTap = { scale = 1f; ox = 0f; oy = 0f }, onTap = { close() }) },
        ) {
            AsyncImage(
                model = url, contentDescription = null, contentScale = ContentScale.Fit,
                modifier = Modifier.fillMaxSize().graphicsLayer(scaleX = scale, scaleY = scale, translationX = ox, translationY = oy),
            )
        }
    }
}

/**
 * Live view of the pane's screen, for things the CLI draws instead of writing to its
 * transcript: /usage, /model and /config pickers, /mcp, etc. Refreshes while open.
 */
@Composable
private fun ScreenPeek(pane: String, onClose: () -> Unit, onError: (String) -> Unit) {
    val app = AixApp.instance
    val scope = rememberCoroutineScope()
    var screen by remember(pane) { mutableStateOf("") }
    LaunchedEffect(pane) {
        while (true) {
            try {
                screen = app.api.screen(pane).lines().dropLastWhile { it.isBlank() }.dropWhile { it.isBlank() }.joinToString("\n")
            } catch (_: Exception) {}
            kotlinx.coroutines.delay(700)
        }
    }
    // app-wide scope: closing the panel must not cancel the Esc it just sent
    fun key(k: String) = app.appScope.launch {
        try { app.api.keys(pane, listOf(k)) } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { onError(e.message ?: "") }
    }
    // Keep phone and laptop aligned. A panel (/usage, /model, …) covers the prompt box,
    // so the mirrored box disappears (text = null) while it is open.
    val box by app.hub.box(pane).collectAsState()
    var boxKnown by remember(pane) { mutableStateOf(false) }   // this agent's box is recognizable
    var sawPanel by remember(pane) { mutableStateOf(false) }
    LaunchedEffect(box) {
        val b = box ?: return@LaunchedEffect
        if (b.text != null) {
            boxKnown = true
            if (sawPanel) onClose()  // closed on the laptop (Esc there): close here too
        } else if (boxKnown) {
            sawPanel = true
        }
    }
    fun close() {
        // X: also close the panel on the laptop, but never send Esc when no panel is
        // open (Esc would interrupt a running turn)
        if (boxKnown && box?.text == null) key("esc")
        onClose()
    }
    Surface(color = MaterialTheme.colorScheme.surfaceVariant, modifier = Modifier.fillMaxWidth()) {
        Column {
            Row(Modifier.fillMaxWidth().padding(start = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("Screen", fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                Spacer(Modifier.weight(1f))
                IconButton(onClick = { close() }) { Icon(Icons.Default.Close, "close screen") }
            }
            Box(
                Modifier.fillMaxWidth().heightIn(max = 340.dp).verticalScroll(rememberScrollState(), reverseScrolling = true)
                    .horizontalScroll(rememberScrollState()).padding(horizontal = 8.dp),
            ) {
                Text(screen, fontFamily = Mono, fontSize = 9.sp, lineHeight = 11.sp, softWrap = false)
            }
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(6.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                listOf("Esc" to "esc", "↑" to "up", "↓" to "down", "←" to "left", "→" to "right", "Tab" to "tab", "⏎" to "enter").forEach { (label, k) ->
                    OutlinedButton(onClick = { key(k) }, contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 12.dp)) { Text(label) }
                }
            }
        }
    }
}

/** The agent's current step list, pinned above the input: one line, tap for all. */
@Composable
private fun PlanCard(plan: List<Step>) {
    var open by remember { mutableStateOf(false) }
    val done = plan.count { it.status == "done" }
    val cur = plan.firstOrNull { it.status == "active" }
    Surface(tonalElevation = 2.dp, modifier = Modifier.fillMaxWidth().clickable { open = !open }) {
        Column(Modifier.padding(horizontal = 12.dp, vertical = 6.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("$done/${plan.size} steps", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                if (!open && cur != null) {
                    Text(" · ${cur.title}", style = MaterialTheme.typography.labelMedium, color = Accent, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                } else {
                    Spacer(Modifier.weight(1f))
                }
                Icon(if (open) Icons.Default.KeyboardArrowDown else Icons.Default.KeyboardArrowUp, if (open) "hide steps" else "show steps", tint = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            if (open) {
                plan.forEach { st ->
                    val (mark, color) = when (st.status) {
                        "done" -> "✓" to Green
                        "active" -> "●" to Accent
                        else -> "○" to MaterialTheme.colorScheme.onSurfaceVariant
                    }
                    Row {
                        Text(mark, color = color, style = MaterialTheme.typography.bodySmall, modifier = Modifier.width(18.dp))
                        Text(
                            st.title, style = MaterialTheme.typography.bodySmall,
                            color = if (st.status == "done") MaterialTheme.colorScheme.onSurfaceVariant else if (st.status == "active") Accent else MaterialTheme.colorScheme.onSurface,
                        )
                    }
                }
            }
        }
    }
}

/** The agent is showing a sign-in screen: open its URL in the phone's browser, then
 *  paste back the code the page shows (or, for a localhost redirect, the address
 *  the browser failed to open: aixd opens it on the laptop). */
@Composable
private fun LoginCard(s: LiveSession, l: Login, onSubmit: (String) -> Unit, onTerminal: () -> Unit) {
    val ctx = LocalContext.current
    val clip = LocalClipboardManager.current
    var code by remember(s.pane_id, l.url) { mutableStateOf("") }
    Surface(color = MaterialTheme.colorScheme.primary.copy(alpha = 0.12f), modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("${agentLabel(s.agent)} needs you to sign in", fontWeight = FontWeight.SemiBold)
            val step = when {
                l.local -> "1. Sign in in the browser. It ends on a page that won't load (localhost). Copy that page's address and paste it below."
                l.code -> "1. Sign in in the browser.\n2. Copy the code the last page shows and paste it below."
                l.device_code != null -> "Sign in in the browser and enter the code ${l.device_code}."
                else -> "Sign in in the browser, then come back here."
            }
            Text(step, style = MaterialTheme.typography.bodySmall)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = {
                    runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(l.url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
                }) { Text("Open sign-in page") }
                OutlinedButton(onClick = { clip.setText(AnnotatedString(l.device_code ?: l.url)) }) {
                    Text(if (l.device_code != null) "Copy code" else "Copy link")
                }
            }
            if (l.code || l.local) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(
                        value = code, onValueChange = { code = it.trim() }, singleLine = true,
                        placeholder = { Text(if (l.local) "http://localhost:…" else "authorization code") },
                        modifier = Modifier.weight(1f),
                    )
                    Button(onClick = { onSubmit(code) }, enabled = code.isNotBlank()) { Text("Send") }
                }
            }
            TextButton(onClick = onTerminal) { Text("Open the terminal instead") }
        }
    }
}

@Composable
private fun ChoiceCard(s: LiveSession, onChoose: (Int) -> Unit, onAnswer: (String) -> Unit, onTerminal: () -> Unit) {
    val ch = s.choice
    Surface(color = Red.copy(alpha = 0.12f), modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("${agentLabel(s.agent)} is asking", fontWeight = FontWeight.SemiBold, color = Red)
            Text(ch?.question.orEmpty(), style = MaterialTheme.typography.bodySmall, fontFamily = if (ch?.unparsed == true) Mono else null, maxLines = 12)
            if (ch != null && ch.options.isNotEmpty()) {
                ch.options.forEachIndexed { i, o ->
                    if (i == ch.writeIn) {
                        // the free-text option ("Write-in...", "Type something else"): type the answer here
                        var answer by remember(ch.question) { mutableStateOf("") }
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            OutlinedTextField(
                                answer, { answer = it },
                                modifier = Modifier.weight(1f),
                                placeholder = { Text("Your own answer…") },
                                maxLines = 4,
                            )
                            IconButton(onClick = { onAnswer(answer); answer = "" }, enabled = answer.isNotBlank()) {
                                Icon(Icons.AutoMirrored.Filled.Send, "send answer")
                            }
                        }
                    } else {
                        OutlinedButton(onClick = { onChoose(i) }, modifier = Modifier.fillMaxWidth()) {
                            Text(o, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        }
                    }
                }
            } else {
                Button(onClick = onTerminal) { Text("Answer in the terminal") }
            }
        }
    }
}

/** One dictation, either through the agent's own /voice (cli) or local whisper. */
private class Dictation(val api: Api, val pane: String, val cli: Boolean, val onText: (String) -> Unit) {
    private var voice: CliVoice? = null
    private var rec: PcmRecorder? = null
    private val buf = ByteArrayOutputStream()

    /** null on success, else an error */
    suspend fun start(): String? {
        if (cli) return CliVoice(api, pane, onText).also { voice = it }.begin()
        rec = PcmRecorder().also { r -> r.start { synchronized(buf) { buf.write(it) } } }
        return null
    }

    /** cli: the text now sitting in the agent's prompt box. whisper: the transcription to insert. */
    suspend fun finish(): String {
        voice?.let { return it.end() }
        rec?.stop()
        val pcm = synchronized(buf) { buf.toByteArray() }
        return if (pcm.size < RATE_MIN_BYTES) "" else api.transcribe(wav(pcm))
    }

    fun abort() {
        voice?.abort()
        rec?.stop()
    }
}

private enum class Mic { Idle, Recording, Locked, Finishing }

// "/model opus" is a command; "/home/me/pic.jpg look at this" (an attached file's path) is not
private val SLASH_CMD = Regex("""^/[A-Za-z][\w:.-]*(\s|$)""")
private fun isSlashCommand(t: String) = SLASH_CMD.containsMatchIn(t)

private fun modeLabel(m: String?) = when (m) {
    "manual", "default" -> "Ask first"
    "acceptEdits", "accept-edits" -> "Accept edits"
    "plan" -> "Plan"
    "auto" -> "Auto"
    "bypassPermissions" -> "Bypass"
    "dontAsk" -> "Don't ask"
    null -> "Mode"
    else -> m
}

/** "claude-opus-5-5" → "opus 5.5"; other names as they are. */
private fun shortModel(m: String): String {
    val c = Regex("^claude-([a-z]+)-(\\d+)-(\\d+)").find(m)
    return if (c != null) "${c.groupValues[1]} ${c.groupValues[2]}.${c.groupValues[3]}" else m
}

/** Small chips above the input: model (`/model`), permission mode (shift+tab on the laptop) and effort. */
@Composable
private fun ModeEffortRow(pane: String, a: AgentInfo, mode: String?, shownEffort: String?, model: String?, onError: (String) -> Unit) {
    val app = AixApp.instance
    val hub = app.hub
    val scope = rememberCoroutineScope()
    var modelMenu by remember { mutableStateOf(false) }
    // the transcript only shows a new model after the next turn: show the pick until then
    var pickedModel by remember(pane) { mutableStateOf<String?>(null) }
    var modelAtPick by remember(pane) { mutableStateOf<String?>(null) }
    LaunchedEffect(model) { if (pickedModel != null && model != modelAtPick) pickedModel = null }
    var modeMenu by remember { mutableStateOf(false) }
    var effortMenu by remember { mutableStateOf(false) }
    // agy shows its effort on screen; claude doesn't, so remember what was picked here
    var picked by remember(pane) { mutableStateOf<String?>(null) }
    val effort = shownEffort ?: picked
    var pending by remember(pane) { mutableStateOf<String?>(null) }
    LaunchedEffect(mode) { if (mode == pending) pending = null }
    LaunchedEffect(pending) { if (pending != null) { kotlinx.coroutines.delay(4000); pending = null } }

    @Composable
    fun Chip(label: String, color: androidx.compose.ui.graphics.Color, onClick: () -> Unit) {
        Row(
            Modifier.clip(RoundedCornerShape(14.dp)).background(color.copy(alpha = 0.16f)).clickable(onClick = onClick)
                .padding(start = 10.dp, end = 4.dp, top = 3.dp, bottom = 3.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(label, fontSize = 12.sp, color = color, fontWeight = FontWeight.Medium)
            Icon(Icons.Default.ArrowDropDown, null, tint = color, modifier = Modifier.size(16.dp))
        }
    }

    Row(Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, top = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        if (a.models.isNotEmpty()) {
            Box {
                val shown = pickedModel ?: model?.let { shortModel(it) }
                Chip(shown ?: "Model", MaterialTheme.colorScheme.onSurfaceVariant) { modelMenu = true }
                DropdownMenu(expanded = modelMenu, onDismissRequest = { modelMenu = false }) {
                    a.models.forEach { m ->
                        DropdownMenuItem(
                            text = { Text(m + if (m == pickedModel) "  ✓" else "") },
                            onClick = {
                                modelMenu = false
                                scope.launch {
                                    try {
                                        app.api.prompt(pane, "/model $m")
                                        pickedModel = m
                                        modelAtPick = model
                                    } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) {
                                        onError(e.message ?: "couldn't switch model")
                                    }
                                }
                            },
                        )
                    }
                }
            }
        }
        if (a.modes.isNotEmpty()) {
            Box {
                val shown = pending ?: mode
                val color = when (shown) {
                    "plan" -> Green
                    "auto", "acceptEdits", "accept-edits", "bypassPermissions", "dontAsk" -> Accent
                    else -> MaterialTheme.colorScheme.onSurfaceVariant
                }
                Chip(if (pending != null) modeLabel(pending) + "…" else modeLabel(mode), color) { modeMenu = true }
                DropdownMenu(expanded = modeMenu, onDismissRequest = { modeMenu = false }) {
                    a.modes.forEach { m ->
                        DropdownMenuItem(
                            text = { Text(modeLabel(m) + if (m == mode) "  ✓" else "") },
                            onClick = { modeMenu = false; if (m != mode) { pending = m; hub.setMode(pane, m) } },
                        )
                    }
                }
            }
        }
        if (a.efforts.isNotEmpty()) {
            Box {
                Chip("Effort" + (effort?.let { ": $it" } ?: ""), MaterialTheme.colorScheme.onSurfaceVariant) { effortMenu = true }
                DropdownMenu(expanded = effortMenu, onDismissRequest = { effortMenu = false }) {
                    a.efforts.forEach { e ->
                        DropdownMenuItem(
                            text = { Text(e + if (e == effort) "  ✓" else "") },
                            onClick = { effortMenu = false; if (hub.setEffort(pane, e)) picked = e },
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun Composer(s: LiveSession, info: Info?, onError: (String) -> Unit, onSlash: () -> Unit) {
    val app = AixApp.instance
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val haptic = LocalHapticFeedback.current
    var text by remember(s.pane_id) { mutableStateOf("") }
    // Mirror of the agent's real prompt box (same text on laptop and phone). When the
    // daemon can't recognize this agent's box, mirror = false and the bar is local.
    val hub = app.hub
    DisposableEffect(s.pane_id) {
        hub.watchBox(s.pane_id)
        onDispose { hub.unwatchBox(s.pane_id) }
    }
    val boxState by hub.box(s.pane_id).collectAsState()
    val mirror = boxState?.text != null
    var lastLocalEdit by remember(s.pane_id) { mutableStateOf(0L) }
    var localPending by remember(s.pane_id) { mutableStateOf(false) }
    fun edit(v: String) {
        text = v
        lastLocalEdit = System.currentTimeMillis()
        localPending = true
    }
    // phone edits → the agent's box (debounced)
    LaunchedEffect(text, localPending) {
        if (mirror && localPending) {
            kotlinx.coroutines.delay(120)
            if (hub.typeInto(s.pane_id, text)) localPending = false
        }
    }
    // the agent's box → phone, unless the user is typing here right now
    LaunchedEffect(boxState) {
        val remote = boxState?.text ?: return@LaunchedEffect
        if (!localPending && System.currentTimeMillis() - lastLocalEdit > 900 && remote != text) text = remote
    }
    LaunchedEffect(Unit) { hub.boxErrors.collect { onError(it) } }
    var mic by remember { mutableStateOf(Mic.Idle) }
    var live by remember { mutableStateOf("") }
    // after CLI dictation the text sits in the agent's own prompt box; Send then just presses Enter
    var dictated by remember(s.pane_id) { mutableStateOf<String?>(null) }
    var current by remember { mutableStateOf<Dictation?>(null) }
    var startJob by remember { mutableStateOf<Job?>(null) }
    val cli = (info?.agents?.get(s.agent)?.voice ?: "whisper") in setOf("hold", "toggle")
    // leaving the screen mid-dictation must release the mic and the laptop's talk key
    DisposableEffect(Unit) { onDispose { current?.abort() } }

    fun finish() {
        val d = current ?: return
        if (mic == Mic.Finishing) return
        mic = Mic.Finishing
        scope.launch {
            startJob?.join()
            try {
                val t = d.finish()
                if (d.cli) {
                    // mirrored: the dictation is in the agent's box, and arrives here by itself
                    if (!mirror) dictated = t.ifBlank { live }.ifBlank { null }
                } else if (t.isNotBlank()) edit((text.trimEnd() + " " + t).trim())
            } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) {
                onError("voice: ${e.message}")
            } finally {
                current = null; live = ""; mic = Mic.Idle
            }
        }
    }

    val micPerm = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.PickMultipleVisualMedia(10)) { uris: List<Uri> ->
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        scope.launch {
            val paths = mutableListOf<String>()
            for (uri in uris) {
                try {
                    val (bytes, mime) = withContext(Dispatchers.IO) {
                        val cr = ctx.contentResolver
                        (cr.openInputStream(uri)!!.use { it.readBytes() }) to (cr.getType(uri) ?: "image/jpeg")
                    }
                    paths += app.api.upload(s.pane_id, bytes, mime)
                } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { onError("upload failed: ${e.message}") }
            }
            if (paths.isNotEmpty()) edit((text.trimEnd() + " " + paths.joinToString(" ") + " ").trimStart())
        }
    }

    val showingCli = cli && !mirror && (mic != Mic.Idle || (dictated != null && text.isEmpty()))
    // "/" menu: the agent's commands (built-ins, skills, plugins), loaded once per pane
    var cmds by remember(s.pane_id) { mutableStateOf<List<SlashCmd>?>(null) }
    val slashQuery = if (text.startsWith("/") && text.none { it.isWhitespace() } && text.count { it == '/' } == 1) text.drop(1).lowercase() else null
    LaunchedEffect(s.pane_id, slashQuery != null) {
        if (slashQuery != null && cmds == null) cmds = try { app.api.commands(s.pane_id) } catch (_: Exception) { emptyList() }
    }
    val suggestions = remember(slashQuery, cmds) {
        if (slashQuery == null) emptyList() else {
            val all = cmds.orEmpty()
            val starts = all.filter { c -> c.name.startsWith(slashQuery) || c.aliases.any { it.startsWith(slashQuery) } }
            val contains = all.filter { c -> c !in starts && (c.name.contains(slashQuery) || c.description.lowercase().contains(slashQuery)) }
            (starts + contains).take(60)
        }
    }
    Surface(tonalElevation = 3.dp) {
        Column(Modifier.fillMaxWidth()) {
            if (slashQuery != null && suggestions.isNotEmpty()) {
                LazyColumn(Modifier.fillMaxWidth().heightIn(max = 260.dp)) {
                    items(suggestions, key = { it.name }) { c ->
                        Column(
                            Modifier.fillMaxWidth().clickable { edit("/${c.name} ") }.padding(horizontal = 16.dp, vertical = 8.dp),
                        ) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text("/${c.name}", fontFamily = Mono, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                                if (c.aliases.isNotEmpty()) {
                                    Text("  " + c.aliases.joinToString(" ") { "/$it" }, fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                                Spacer(Modifier.weight(1f))
                                if (c.source != "built-in") Text(c.source, fontSize = 10.sp, color = Accent)
                            }
                            if (c.description.isNotBlank()) {
                                Text(c.description, fontSize = 12.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    }
                }
                HorizontalDivider()
            } else if (slashQuery != null && cmds == null) {
                Text("loading commands…", fontSize = 12.sp, modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp))
            }
            if (mic == Mic.Recording) {
                Text(
                    "↑ slide up to lock",
                    style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.align(Alignment.End).padding(end = 16.dp, top = 4.dp),
                )
            } else if (mic == Mic.Locked) {
                Text(
                    "🔒 recording — tap ■ to finish",
                    style = MaterialTheme.typography.labelSmall, color = Red,
                    modifier = Modifier.align(Alignment.End).padding(end = 16.dp, top = 4.dp),
                )
            }
            val agentInfo = info?.agents?.get(s.agent)
            if (!agentInfo?.modes.isNullOrEmpty() || !agentInfo?.efforts.isNullOrEmpty() || !agentInfo?.models.isNullOrEmpty()) {
                ModeEffortRow(s.pane_id, agentInfo!!, boxState?.mode, boxState?.effort, s.ctx?.model, onError)
            }
            Row(Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 6.dp), verticalAlignment = Alignment.Bottom) {
                IconButton(onClick = { picker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly)) }, modifier = Modifier.size(40.dp)) {
                    Icon(Icons.Default.AttachFile, "attach image", modifier = Modifier.size(22.dp))
                }
                val fieldValue = if (showingCli) (if (mic != Mic.Idle) live else dictated.orEmpty()) else text
                val hint = when (mic) {
                    Mic.Recording, Mic.Locked -> "listening…"
                    Mic.Finishing -> "transcribing…"
                    Mic.Idle -> "Message ${agentLabel(s.agent)}"
                }
                // compact pill instead of a Material text field: less height, smaller text
                Row(
                    Modifier.weight(1f).heightIn(min = 40.dp, max = 150.dp).clip(RoundedCornerShape(20.dp))
                        .background(MaterialTheme.colorScheme.surfaceVariant).padding(start = 14.dp, end = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Box(Modifier.weight(1f).padding(vertical = 9.dp)) {
                        if (fieldValue.isEmpty()) {
                            Text(hint, fontSize = 15.sp, color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.7f), maxLines = 1)
                        }
                        BasicTextField(
                            value = fieldValue,
                            onValueChange = { if (!showingCli) edit(it) },
                            readOnly = showingCli,
                            textStyle = TextStyle(fontSize = 15.sp, lineHeight = 20.sp, color = MaterialTheme.colorScheme.onSurface),
                            cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
                            maxLines = 6,
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                    if (showingCli && mic == Mic.Idle) {
                        // discard: clear the agent's prompt box (Ctrl+U; Esc would interrupt a running turn)
                        IconButton(onClick = {
                            scope.launch {
                                try { app.api.keys(s.pane_id, listOf("ctrl+u")) } catch (_: Exception) {}
                                dictated = null
                            }
                        }, modifier = Modifier.size(32.dp)) { Icon(Icons.Default.Close, "discard dictation", modifier = Modifier.size(18.dp)) }
                    }
                }
                // hold to talk; slide up to lock; when locked, tap to finish
                Box(
                    Modifier.padding(start = 4.dp).size(40.dp).clip(CircleShape)
                        .background(if (mic == Mic.Idle) MaterialTheme.colorScheme.surfaceVariant else Red)
                        .pointerInput(s.pane_id, cli) {
                            awaitEachGesture {
                                val down = awaitFirstDown()
                                if (mic == Mic.Locked) { finish(); return@awaitEachGesture }
                                if (mic != Mic.Idle) return@awaitEachGesture
                                if (ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                                    micPerm.launch(Manifest.permission.RECORD_AUDIO); return@awaitEachGesture
                                }
                                val d = Dictation(app.api, s.pane_id, cli) { t -> live = t }
                                current = d
                                mic = Mic.Recording
                                dictated = null
                                startJob = scope.launch {
                                    val err = d.start()
                                    if (err != null) { onError(err); current = null; mic = Mic.Idle }
                                }
                                val lockPx = 72.dp.toPx()
                                var locked = false
                                try {
                                    while (true) {
                                        val ev = awaitPointerEvent()
                                        val ch = ev.changes.firstOrNull { it.id == down.id } ?: break
                                        if (!ch.pressed) break
                                        if (!locked && down.position.y - ch.position.y > lockPx && mic == Mic.Recording) {
                                            locked = true
                                            mic = Mic.Locked
                                            haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                                        }
                                    }
                                } finally {
                                    // also when the gesture is cancelled (recomposition, a dialog, leaving)
                                    if (!locked) finish()
                                }
                            }
                        },
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        if (mic == Mic.Locked) Icons.Default.Stop else Icons.Default.Mic,
                        if (mic == Mic.Locked) "finish recording" else "hold to talk",
                        tint = if (mic == Mic.Idle) MaterialTheme.colorScheme.onSurface else Color.White,
                    )
                }
                if (dictated != null && text.isBlank() && mic == Mic.Idle) {
                    IconButton(onClick = {
                        scope.launch {
                            try { app.api.keys(s.pane_id, listOf("enter")); dictated = null } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { onError(e.message ?: "") }
                        }
                    }) { Icon(Icons.AutoMirrored.Filled.Send, "send dictation", tint = Green) }
                } else if (s.busy && text.isBlank()) {
                    IconButton(onClick = { scope.launch { try { app.api.keys(s.pane_id, listOf("esc")) } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { onError(e.message ?: "") } } }) {
                        Icon(Icons.Default.Stop, "interrupt", tint = Red)
                    }
                } else {
                    IconButton(
                        onClick = {
                            val t = text.trim()
                            if (t.isEmpty()) return@IconButton
                            scope.launch {
                                try {
                                    if (mirror) {
                                        // make sure the box holds exactly this, then press Enter (ordered on one socket)
                                        hub.typeInto(s.pane_id, text)
                                        hub.submit(s.pane_id)
                                        localPending = false
                                        lastLocalEdit = System.currentTimeMillis()
                                    } else {
                                        app.api.prompt(s.pane_id, t)
                                    }
                                    text = ""
                                    if (isSlashCommand(t)) onSlash()
                                } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { onError(e.message ?: "send failed") }
                            }
                        },
                        enabled = text.isNotBlank() && s.status != "blocked",
                    ) { Icon(Icons.AutoMirrored.Filled.Send, "send", tint = MaterialTheme.colorScheme.primary) }
                }
            }
        }
    }
}

private const val RATE_MIN_BYTES = 16000 // 0.5 s of 16 kHz s16 audio

package org.nigredo.aix.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.TextButton
import androidx.compose.runtime.rememberCoroutineScope
import kotlinx.coroutines.launch
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.CloudOff
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import org.nigredo.aix.AixApp
import org.nigredo.aix.HistItem
import org.nigredo.aix.LiveSession
import org.nigredo.aix.agentLabel
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

@OptIn(ExperimentalMaterial3Api::class, ExperimentalFoundationApi::class)
@Composable
fun InboxScreen(open: (pane: String?, agent: String?, sid: String?) -> Unit, newSession: () -> Unit, repair: () -> Unit) {
    val app = AixApp.instance
    val live by app.hub.live.collectAsState()
    val connected by app.hub.connected.collectAsState()
    val err by app.hub.lastError.collectAsState()
    val usage by app.hub.usage.collectAsState()
    var usageOpen by remember { mutableStateOf(app.prefs.usageExpanded) }
    var q by remember { mutableStateOf("") }
    var agent by remember { mutableStateOf<String?>(null) }
    var history by remember { mutableStateOf<List<HistItem>>(emptyList()) }
    var loadErr by remember { mutableStateOf<String?>(null) }
    var tick by remember { mutableStateOf(0) }
    var menuLive by remember { mutableStateOf<LiveSession?>(null) }
    var menuHist by remember { mutableStateOf<HistItem?>(null) }
    var confirmClose by remember { mutableStateOf<LiveSession?>(null) }
    var actionErr by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    fun act(block: suspend () -> Unit) = scope.launch { try { block() } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { actionErr = e.message } }

    LaunchedEffect(q, agent, tick, connected) {
        delay(if (q.isBlank()) 0 else 250)
        try {
            history = app.api.sessions(q, agent).history
            loadErr = null
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) {
            loadErr = e.message
        }
    }

    val waiting = live.filter { it.needsYou || it.status == "done" }
    val running = live.filter { it !in waiting }
    val liveKeys = live.mapNotNull { s -> s.sid?.let { "${s.agent}/$it" } }.toSet()

    menuLive?.let { m ->
        ModalBottomSheet(onDismissRequest = { menuLive = null }) {
            SheetTitle("${agentLabel(m.agent)} · ${m.cwd?.substringAfterLast('/') ?: ""}", m.title)
            SheetItem("Open") { menuLive = null; open(m.pane_id, m.agent, m.sid) }
            if (m.busy) SheetItem("Interrupt (Esc)") { menuLive = null; act { app.api.keys(m.pane_id, listOf("esc")) } }
            SheetItem("Close session", danger = true) { menuLive = null; confirmClose = m }
            Spacer(Modifier.height(24.dp))
        }
    }
    menuHist?.let { h ->
        ModalBottomSheet(onDismissRequest = { menuHist = null }) {
            SheetTitle("${agentLabel(h.agent)} · ${h.cwd?.substringAfterLast('/') ?: "?"}", h.title)
            SheetItem("Open") { menuHist = null; open(null, h.agent, h.id) }
            SheetItem("Resume on laptop") {
                menuHist = null
                act { val l = app.api.resume(h.agent, h.id, force = true); open(l.pane_id, l.agent, l.sid) }
            }
            Spacer(Modifier.height(24.dp))
        }
    }
    confirmClose?.let { m ->
        AlertDialog(
            onDismissRequest = { confirmClose = null },
            title = { Text("Close this session?") },
            text = { Text("Stops ${agentLabel(m.agent)} in its pane on the laptop. The conversation is kept and can be resumed later.") },
            confirmButton = { TextButton(onClick = { confirmClose = null; act { app.api.close(m.pane_id) } }) { Text("Close", color = Red) } },
            dismissButton = { TextButton(onClick = { confirmClose = null }) { Text("Cancel") } },
        )
    }
    actionErr?.let { e ->
        AlertDialog(onDismissRequest = { actionErr = null }, confirmButton = { TextButton(onClick = { actionErr = null }) { Text("OK") } }, text = { Text(e) })
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("aix") },
                actions = {
                    if (!connected) Icon(Icons.Default.CloudOff, "offline", tint = Red, modifier = Modifier.padding(end = 8.dp))
                    IconButton(onClick = { tick++; app.hub.reconnect(); scope.launch { app.refreshTheme() } }) { Icon(Icons.Default.Refresh, "refresh") }
                    IconButton(onClick = repair) { Icon(Icons.Default.Settings, "pairing") }
                },
            )
        },
        floatingActionButton = {
            ExtendedFloatingActionButton(onClick = newSession, icon = { Icon(Icons.Default.Add, null) }, text = { Text("New") })
        },
    ) { pad ->
        LazyColumn(
            Modifier.fillMaxSize().padding(pad),
            contentPadding = PaddingValues(start = 12.dp, end = 12.dp, bottom = 96.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (!connected) {
                item {
                    Text(
                        "Not connected to the laptop" + (err?.let { ": $it" } ?: "") + ". Check Tailscale on this phone.",
                        color = Red, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(4.dp),
                    )
                }
            }
            item(key = "usage") {
                Column(Modifier.padding(top = 4.dp)) {
                    UsageCard(
                        usage, usageOpen,
                        onToggle = { usageOpen = !usageOpen; app.prefs.usageExpanded = usageOpen },
                        onRefresh = { app.hub.refreshUsage() },
                    )
                }
            }
            if (waiting.isNotEmpty()) {
                item { Section("Needs you") }
                items(waiting, key = { "w" + it.pane_id }) { s -> LiveCard(s, onLongClick = { menuLive = s }) { open(s.pane_id, s.agent, s.sid) } }
            }
            if (running.isNotEmpty()) {
                item { Section("Live") }
                items(running, key = { "l" + it.pane_id }) { s -> LiveCard(s, onLongClick = { menuLive = s }) { open(s.pane_id, s.agent, s.sid) } }
            }
            item {
                Section("All sessions")
                OutlinedTextField(
                    q, { q = it }, singleLine = true, placeholder = { Text("Search title, folder, prompt") },
                    leadingIcon = { Icon(Icons.Default.Search, null) }, modifier = Modifier.fillMaxWidth(),
                )
                LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
                    items(listOf(null, "claude", "codex", "agy")) { a ->
                        FilterChip(selected = agent == a, onClick = { agent = a }, label = { Text(if (a == null) "All" else agentLabel(a)) })
                    }
                }
                loadErr?.let { Text(it, color = Red, style = MaterialTheme.typography.bodySmall) }
            }
            items(history, key = { "h" + it.agent + it.id }) { h ->
                HistCard(h, isLive = "${h.agent}/${h.id}" in liveKeys, onLongClick = {
                    val l = h.live ?: live.firstOrNull { it.agent == h.agent && it.sid == h.id }
                    if (l != null) menuLive = l else menuHist = h
                }) { open(h.live?.pane_id, h.agent, h.id) }
            }
        }
    }
}

@Composable
private fun SheetTitle(title: String, sub: String?) {
    Column(Modifier.padding(horizontal = 24.dp, vertical = 8.dp)) {
        Text(title, style = MaterialTheme.typography.titleMedium)
        sub?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2) }
    }
}

@Composable
private fun SheetItem(label: String, danger: Boolean = false, onClick: () -> Unit) {
    Text(
        label,
        color = if (danger) Red else MaterialTheme.colorScheme.onSurface,
        style = MaterialTheme.typography.bodyLarge,
        modifier = Modifier.fillMaxWidth().clickable(onClick = onClick).padding(horizontal = 24.dp, vertical = 14.dp),
    )
}

@Composable
private fun Section(t: String) {
    Text(t, style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.primary, modifier = Modifier.padding(top = 12.dp, bottom = 2.dp))
}

@Composable
fun StatusDot(status: String) {
    Box(Modifier.size(10.dp).clip(CircleShape).background(statusColor(status)))
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun LiveCard(s: LiveSession, onLongClick: () -> Unit, onClick: () -> Unit) {
    Card(
        Modifier.fillMaxWidth().combinedClickable(onClick = onClick, onLongClick = onLongClick),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
    ) {
        Column(Modifier.padding(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                StatusDot(s.status)
                Spacer(Modifier.width(8.dp))
                Text(agentLabel(s.agent), fontWeight = FontWeight.SemiBold)
                Spacer(Modifier.width(8.dp))
                Text(s.status, style = MaterialTheme.typography.labelMedium, color = statusColor(s.status))
                Spacer(Modifier.weight(1f))
                Text(s.cwd?.substringAfterLast('/') ?: "", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            s.title?.let { Text(it, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 4.dp)) }
            if (s.needsYou) {
                Text(
                    if (s.login != null) "sign-in needed: open the session"
                    else s.choice?.question?.lines()?.lastOrNull { it.isNotBlank() } ?: "waiting on a dialog",
                    style = MaterialTheme.typography.bodySmall, color = Red, maxLines = 2, overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

private val fmt = SimpleDateFormat("d MMM HH:mm", Locale.getDefault())

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun HistCard(h: HistItem, isLive: Boolean, onLongClick: () -> Unit, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).combinedClickable(onClick = onClick, onLongClick = onLongClick).padding(horizontal = 6.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(h.title, maxLines = 1, overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.Medium)
            Text(
                "${agentLabel(h.agent)} · ${h.cwd?.substringAfterLast('/') ?: "?"} · ${fmt.format(Date((h.updated * 1000).toLong()))}",
                style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1,
            )
        }
        if (isLive) StatusDot(h.live?.status ?: "idle")
    }
}

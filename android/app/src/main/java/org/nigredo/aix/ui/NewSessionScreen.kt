package org.nigredo.aix.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.ArrowUpward
import androidx.compose.material.icons.filled.CreateNewFolder
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.FolderSpecial
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch
import org.nigredo.aix.AixApp
import org.nigredo.aix.FsList
import org.nigredo.aix.Info
import org.nigredo.aix.LiveSession

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NewSessionScreen(back: () -> Unit, started: (LiveSession) -> Unit) {
    val app = AixApp.instance
    val scope = rememberCoroutineScope()
    var info by remember { mutableStateOf<Info?>(null) }
    var agent by remember { mutableStateOf("claude") }
    var model by remember { mutableStateOf<String?>(null) }
    var modelMenu by remember { mutableStateOf(false) }
    var path by remember { mutableStateOf<String?>(null) }
    var listing by remember { mutableStateOf<FsList?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var mkdirOpen by remember { mutableStateOf(false) }

    LaunchedEffect(Unit) {
        try { info = app.api.info() } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { err = e.message }
    }
    LaunchedEffect(path) {
        try { listing = app.api.fs(path); err = null } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { err = e.message }
    }

    Scaffold(topBar = {
        TopAppBar(title = { Text("New session") }, navigationIcon = { IconButton(onClick = back) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "back") } })
    }) { pad ->
        Column(Modifier.fillMaxSize().padding(pad).padding(horizontal = 12.dp)) {
            LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                items(info?.agents?.entries?.toList() ?: emptyList()) { (k, a) ->
                    FilterChip(
                        selected = agent == k, enabled = a.installed,
                        onClick = { agent = k; model = null },
                        label = { Text(a.label.ifBlank { k }) },
                    )
                }
            }
            val models = info?.agents?.get(agent)?.models ?: emptyList()
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Model: ", color = MaterialTheme.colorScheme.onSurfaceVariant)
                Column {
                    TextButton(onClick = { modelMenu = true }, enabled = models.isNotEmpty()) { Text(model ?: "default") }
                    DropdownMenu(expanded = modelMenu, onDismissRequest = { modelMenu = false }) {
                        DropdownMenuItem(text = { Text("default") }, onClick = { model = null; modelMenu = false })
                        models.forEach { m -> DropdownMenuItem(text = { Text(m) }, onClick = { model = m; modelMenu = false }) }
                    }
                }
            }
            HorizontalDivider()
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(vertical = 6.dp)) {
                IconButton(onClick = { path = listing?.parent }, enabled = listing?.path != null) { Icon(Icons.Default.ArrowUpward, "up") }
                Text(listing?.path ?: "Allowed folders", style = MaterialTheme.typography.labelLarge, modifier = Modifier.weight(1f), maxLines = 2)
                IconButton(onClick = { mkdirOpen = true }, enabled = listing?.path != null) { Icon(Icons.Default.CreateNewFolder, "new folder") }
            }
            LazyColumn(Modifier.weight(1f)) {
                items(listing?.entries ?: emptyList(), key = { it.path }) { e ->
                    Row(
                        Modifier.fillMaxWidth().clickable { path = e.path }.padding(vertical = 12.dp, horizontal = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(if (e.git) Icons.Default.FolderSpecial else Icons.Default.Folder, null, tint = if (e.git) Accent else MaterialTheme.colorScheme.onSurfaceVariant)
                        Spacer(Modifier.width(12.dp))
                        Text(e.name)
                    }
                }
            }
            err?.let { Text(it, color = Red, style = MaterialTheme.typography.bodySmall) }
            Button(
                onClick = {
                    val p = listing?.path ?: return@Button
                    busy = true
                    scope.launch {
                        try { started(app.api.newSession(agent, p, model)) } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { err = e.message } finally { busy = false }
                    }
                },
                enabled = listing?.path != null && !busy,
                modifier = Modifier.fillMaxWidth().height(56.dp).padding(bottom = 4.dp),
            ) { Text(if (busy) "Starting…" else "Start ${info?.agents?.get(agent)?.label ?: agent} here") }
            Spacer(Modifier.height(8.dp))
        }
    }

    if (mkdirOpen) {
        var name by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { mkdirOpen = false },
            title = { Text("New folder") },
            text = { OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("Name") }) },
            confirmButton = {
                TextButton(onClick = {
                    val parent = listing?.path ?: return@TextButton
                    scope.launch {
                        try { path = app.api.mkdir(parent, name.trim()) } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { err = e.message }
                        mkdirOpen = false
                    }
                }, enabled = name.isNotBlank()) { Text("Create") }
            },
            dismissButton = { OutlinedButton(onClick = { mkdirOpen = false }) { Text("Cancel") } },
        )
    }
}

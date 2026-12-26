package org.nigredo.aix.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import androidx.activity.compose.rememberLauncherForActivityResult
import kotlinx.coroutines.launch
import org.nigredo.aix.AixApp
import org.nigredo.aix.PairPayload
import org.nigredo.aix.json

@Composable
fun PairScreen(onPaired: () -> Unit) {
    val app = AixApp.instance
    var url by remember { mutableStateOf(app.prefs.url) }
    var token by remember { mutableStateOf("") }
    var status by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()

    fun tryPair(u: String, t: String) {
        busy = true
        status = "Connecting…"
        val oldUrl = app.prefs.url
        val oldTok = app.prefs.token
        app.prefs.url = u.trim()
        app.prefs.token = t.trim()
        scope.launch {
            try {
                val info = app.api.info()
                status = "Paired with ${info.host}"
                onPaired()
            } catch (e: Exception) {
                app.prefs.url = oldUrl
                app.prefs.token = oldTok
                status = "Could not connect: ${e.message}\n\nIs Tailscale on, on this phone? Is `aix doctor` happy on the laptop?"
            } finally {
                busy = false
            }
        }
    }

    val scan = rememberLauncherForActivityResult(ScanContract()) { r ->
        val txt = r.contents ?: return@rememberLauncherForActivityResult
        try {
            val p = json.decodeFromString(PairPayload.serializer(), txt)
            url = p.url; token = p.token
            tryPair(p.url, p.token)
        } catch (e: Exception) {
            status = "That QR code isn't an aix pairing code."
        }
    }

    Column(
        Modifier.fillMaxSize().systemBarsPadding().padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Spacer(Modifier.height(24.dp))
        Text("aix", style = MaterialTheme.typography.displaySmall, color = MaterialTheme.colorScheme.primary)
        Text(
            "Run `aix pair` on your laptop and scan the code. Both devices must be on the same tailnet.",
            style = MaterialTheme.typography.bodyLarge,
        )
        Button(
            onClick = {
                scan.launch(ScanOptions().setPrompt("Scan the code shown by `aix pair`").setBeepEnabled(false).setOrientationLocked(false))
            },
            enabled = !busy,
            modifier = Modifier.fillMaxWidth().height(56.dp),
        ) {
            Icon(Icons.Default.QrCodeScanner, null)
            Text("  Scan pairing code")
        }
        Text("or enter it by hand", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.onSurfaceVariant)
        OutlinedTextField(url, { url = it }, label = { Text("URL (https://laptop.tailnet.ts.net)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
        OutlinedTextField(
            token, { token = it }, label = { Text("Token") }, singleLine = true,
            visualTransformation = PasswordVisualTransformation(), modifier = Modifier.fillMaxWidth(),
        )
        OutlinedButton(onClick = { tryPair(url, token) }, enabled = !busy && url.isNotBlank() && token.isNotBlank()) { Text("Connect") }
        status?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
    }
}

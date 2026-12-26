package org.nigredo.aix

import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.widget.Toast
import androidx.core.app.RemoteInput
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** Notification actions: answer a dialog or reply with a new prompt, without opening the app. */
class ActionReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        val pane = intent.getStringExtra("pane") ?: return
        val kind = intent.getStringExtra("kind") ?: return
        val index = intent.getIntExtra("index", -1)
        val reply = RemoteInput.getResultsFromIntent(intent)?.getCharSequence(AixService.KEY_REPLY)?.toString()
        val pending = goAsync()
        val api = AixApp.instance.api
        CoroutineScope(Dispatchers.IO).launch {
            val err = try {
                when (kind) {
                    "choose" -> api.choose(pane, index)
                    "reply" -> if (!reply.isNullOrBlank()) api.prompt(pane, reply)
                }
                null
            } catch (e: Exception) {
                e.message
            }
            withContext(Dispatchers.Main) {
                ctx.getSystemService(NotificationManager::class.java).cancel(1000 + (pane.hashCode() and 0xffff))
                if (err != null) Toast.makeText(ctx, "aix: $err", Toast.LENGTH_LONG).show()
                pending.finish()
            }
        }
    }
}

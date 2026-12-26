package org.nigredo.aix

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.RemoteInput
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch

/**
 * Keeps the push channel open while the app is in the background and turns
 * "needs you" / "finished" events into actionable notifications (the inbox).
 */
class AixService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val app = AixApp.instance
        startForeground(ID_ONGOING, ongoing("connecting…"), ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING)
        app.hub.start()
        scope.launch {
            combine(app.hub.connected, app.hub.live) { c, l -> c to l }.collect { (c, l) ->
                val working = l.count { it.busy }
                val waiting = l.count { it.needsYou }
                val text = when {
                    !c -> "offline — retrying"
                    waiting > 0 -> "$waiting waiting for you · $working working"
                    working > 0 -> "$working working"
                    else -> "${l.size} sessions idle"
                }
                getSystemService(NotificationManager::class.java).notify(ID_ONGOING, ongoing(text))
            }
        }
        scope.launch {
            app.hub.attention.collect { notifyAttention(this@AixService, it) }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int = START_STICKY

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    private fun ongoing(text: String): Notification =
        NotificationCompat.Builder(this, AixApp.CH_SERVICE)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("aix")
            .setContentText(text)
            .setOngoing(true)
            .setSilent(true)
            .setContentIntent(openIntent(this, null))
            .build()

    companion object {
        const val ID_ONGOING = 1
        const val KEY_REPLY = "reply"

        fun start(ctx: Context) {
            ctx.startForegroundService(Intent(ctx, AixService::class.java))
        }

        fun stop(ctx: Context) {
            ctx.stopService(Intent(ctx, AixService::class.java))
        }

        fun openIntent(ctx: Context, pane: String?): PendingIntent {
            val i = Intent(ctx, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
                if (pane != null) putExtra("pane", pane)
            }
            return PendingIntent.getActivity(ctx, pane?.hashCode() ?: 0, i, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        }

        private fun action(ctx: Context, pane: String, kind: String, index: Int = -1, code: Int): PendingIntent {
            val i = Intent(ctx, ActionReceiver::class.java).apply {
                putExtra("pane", pane); putExtra("kind", kind); putExtra("index", index)
            }
            // replies need a mutable intent so RemoteInput can attach the text
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (kind == "reply") PendingIntent.FLAG_MUTABLE else PendingIntent.FLAG_IMMUTABLE)
            return PendingIntent.getBroadcast(ctx, code, i, flags)
        }

        fun notifyAttention(ctx: Context, s: LiveSession) {
            if (AixApp.instance.viewingPane == s.pane_id) return
            val nm = ctx.getSystemService(NotificationManager::class.java)
            val id = 1000 + (s.pane_id.hashCode() and 0xffff)
            val who = "${agentLabel(s.agent)} · ${s.cwd?.substringAfterLast('/') ?: ""}"
            val b = NotificationCompat.Builder(ctx, AixApp.CH_ATTENTION)
                .setSmallIcon(R.drawable.ic_stat)
                .setAutoCancel(true)
                .setContentIntent(openIntent(ctx, s.pane_id))
                .setCategory(NotificationCompat.CATEGORY_MESSAGE)
            val ch = s.choice
            if (s.status == "blocked") {
                b.setContentTitle("$who needs you")
                b.setContentText(ch?.question?.lines()?.lastOrNull { it.isNotBlank() } ?: "waiting on a dialog")
                b.setStyle(NotificationCompat.BigTextStyle().bigText((ch?.question ?: "") + "\n\n" + (ch?.options?.joinToString("\n") { "• $it" } ?: "")))
                if (ch != null && ch.options.isNotEmpty() && !ch.unparsed) {
                    val yes = ch.options.indexOfFirst { it.trim().lowercase().startsWith("yes") }.takeIf { it >= 0 } ?: 0
                    val no = ch.options.indexOfLast { it.trim().lowercase().startsWith("no") }.takeIf { it >= 0 } ?: (ch.options.size - 1)
                    b.addAction(0, ch.options[yes].take(24), action(ctx, s.pane_id, "choose", yes, id * 10 + 1))
                    if (no != yes) b.addAction(0, ch.options[no].take(24), action(ctx, s.pane_id, "choose", no, id * 10 + 2))
                }
            } else {
                b.setContentTitle("$who finished")
                b.setContentText(s.title ?: "ready for the next prompt")
                val ri = RemoteInput.Builder(KEY_REPLY).setLabel("Reply to ${agentLabel(s.agent)}").build()
                b.addAction(
                    NotificationCompat.Action.Builder(0, "Reply", action(ctx, s.pane_id, "reply", -1, id * 10 + 3))
                        .addRemoteInput(ri).setAllowGeneratedReplies(false).build()
                )
            }
            nm.notify(id, b.build())
        }
    }
}

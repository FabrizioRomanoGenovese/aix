package org.nigredo.aix

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import coil.ImageLoader
import coil.ImageLoaderFactory

class AixApp : Application(), ImageLoaderFactory {
    lateinit var prefs: Prefs
    lateinit var api: Api
    lateinit var hub: LiveHub

    /** herdr's theme; cached so the app starts in the right colours before it connects */
    val theme = kotlinx.coroutines.flow.MutableStateFlow<ThemeResp?>(null)

    suspend fun refreshTheme() {
        try {
            val raw = api.theme()
            theme.value = json.decodeFromString(ThemeResp.serializer(), raw)
            prefs.themeJson = raw
        } catch (_: Exception) {
        }
    }

    /** for fire-and-forget calls that must outlive the screen element that started them */
    val appScope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.Main)

    /** pane currently open on screen (no notifications for it) */
    @Volatile var viewingPane: String? = null

    override fun onCreate() {
        super.onCreate()
        instance = this
        prefs = Prefs(this)
        api = Api(prefs)
        hub = LiveHub(api, prefs)
        prefs.themeJson.takeIf { it.isNotBlank() }?.let {
            theme.value = try { json.decodeFromString(ThemeResp.serializer(), it) } catch (_: Exception) { null }
        }
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH_ATTENTION, "Needs you", NotificationManager.IMPORTANCE_HIGH).apply {
            description = "An agent is waiting for an answer or finished its turn"
        })
        nm.createNotificationChannel(NotificationChannel(CH_SERVICE, "Connection", NotificationManager.IMPORTANCE_MIN).apply {
            description = "Keeps the link to your laptop open"
        })
        hub.start()
    }

    // Images come from the daemon (auth header added by the shared OkHttp client).
    override fun newImageLoader(): ImageLoader = ImageLoader.Builder(this).okHttpClient(api.http).crossfade(true).build()

    companion object {
        const val CH_ATTENTION = "attention"
        const val CH_SERVICE = "service"
        lateinit var instance: AixApp
    }
}

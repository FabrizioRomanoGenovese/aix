package org.nigredo.aix

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import org.nigredo.aix.ui.AixTheme
import org.nigredo.aix.ui.InboxScreen
import org.nigredo.aix.ui.NewSessionScreen
import org.nigredo.aix.ui.PairScreen
import org.nigredo.aix.ui.SessionScreen
import org.nigredo.aix.ui.TerminalScreen

class MainActivity : ComponentActivity() {
    private var openPane by mutableStateOf<String?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        openPane = intent.getStringExtra("pane")
        val app = AixApp.instance
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
        if (app.prefs.paired && app.prefs.stayConnected) AixService.start(this)
        setContent {
            AixTheme {
                val nav = rememberNavController()
                val start = if (app.prefs.paired) "inbox" else "pair"
                LaunchedEffect(openPane) {
                    openPane?.let { nav.navigate("session?pane=${Uri.encode(it)}"); openPane = null }
                }
                NavHost(nav, startDestination = start) {
                    composable("pair") {
                        PairScreen(onPaired = {
                            AixService.start(this@MainActivity)
                            app.hub.reconnect()
                            nav.navigate("inbox") { popUpTo("pair") { inclusive = true } }
                        })
                    }
                    composable("inbox") {
                        InboxScreen(
                            open = { pane, agent, sid ->
                                nav.navigate("session?pane=${Uri.encode(pane ?: "")}&agent=${agent ?: ""}&sid=${sid ?: ""}")
                            },
                            newSession = { nav.navigate("new") },
                            repair = { nav.navigate("pair") },
                        )
                    }
                    composable("new") {
                        NewSessionScreen(back = { nav.popBackStack() }, started = { s ->
                            nav.navigate("session?pane=${Uri.encode(s.pane_id)}&agent=${s.agent ?: ""}&sid=${s.sid ?: ""}") {
                                popUpTo("inbox")
                            }
                        })
                    }
                    composable(
                        "session?pane={pane}&agent={agent}&sid={sid}",
                        arguments = listOf(
                            navArgument("pane") { type = NavType.StringType; defaultValue = "" },
                            navArgument("agent") { type = NavType.StringType; defaultValue = "" },
                            navArgument("sid") { type = NavType.StringType; defaultValue = "" },
                        ),
                    ) { e ->
                        val a = e.arguments!!
                        SessionScreen(
                            pane0 = a.getString("pane").orEmpty().ifBlank { null },
                            agent0 = a.getString("agent").orEmpty().ifBlank { null },
                            sid0 = a.getString("sid").orEmpty().ifBlank { null },
                            back = { nav.popBackStack() },
                            terminal = { pane -> nav.navigate("term/${Uri.encode(pane)}") },
                        )
                    }
                    composable("term/{pane}") { e ->
                        TerminalScreen(pane = e.arguments!!.getString("pane")!!, back = { nav.popBackStack() })
                    }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        intent.getStringExtra("pane")?.let { openPane = it }
    }
}

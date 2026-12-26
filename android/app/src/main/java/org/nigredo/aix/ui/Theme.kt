package org.nigredo.aix.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.text.font.FontFamily
import org.nigredo.aix.AixApp
import org.nigredo.aix.Palette

val Mono = FontFamily.Monospace

/** The palette in use (herdr's theme, sent by aixd). Reading it in a composable recomposes on change. */
object Pal {
    var current by mutableStateOf(Palette())
}

private fun c(hex: String, fallback: Color): Color = try {
    Color(android.graphics.Color.parseColor(hex))
} catch (_: Exception) {
    fallback
}

val Accent: Color get() = c(Pal.current.accent, Color(0xFFD97757))
val Green: Color get() = c(Pal.current.green, Color(0xFF4CAF7A))
val Red: Color get() = c(Pal.current.red, Color(0xFFE0605A))
val Amber: Color get() = c(Pal.current.yellow, Color(0xFFE5A93B))

@Composable
fun AixTheme(content: @Composable () -> Unit) {
    val app = AixApp.instance
    val theme by app.theme.collectAsState()
    LaunchedEffect(Unit) { app.refreshTheme() }
    val sysDark = isSystemInDarkTheme()
    val p = theme?.let { if (sysDark) it.dark else it.light } ?: Palette()
    Pal.current = p
    val bg = c(p.bg, Color(0xFF101114))
    val dark = bg.luminance() < 0.5f
    val accent = c(p.accent, Color(0xFFD97757))
    val text = c(p.text, Color(0xFFE8E8EA))
    val onAccent = if (accent.luminance() > 0.45f) Color(0xFF111111) else Color.White
    val scheme = if (dark) darkColorScheme(
        primary = accent,
        onPrimary = onAccent,
        secondary = c(p.muted, Color(0xFF9AA4B2)),
        background = bg,
        onBackground = text,
        surface = bg,
        onSurface = text,
        surfaceVariant = c(p.selection, Color(0xFF22252B)),
        onSurfaceVariant = c(p.muted, Color(0xFFA9ADB5)),
        surfaceContainer = c(p.surface, Color(0xFF16181C)),
        surfaceContainerHigh = c(p.selection, Color(0xFF22252B)),
        outline = c(p.border, Color(0xFF3A3E46)),
        error = c(p.red, Color(0xFFE0605A)),
    ) else lightColorScheme(
        primary = accent,
        onPrimary = onAccent,
        secondary = c(p.muted, Color(0xFF5B6472)),
        background = bg,
        onBackground = text,
        surface = bg,
        onSurface = text,
        surfaceVariant = c(p.selection, Color(0xFFF0EEEA)),
        onSurfaceVariant = c(p.muted, Color(0xFF5B6472)),
        surfaceContainer = c(p.surface, Color(0xFFF4F2EE)),
        surfaceContainerHigh = c(p.selection, Color(0xFFF0EEEA)),
        outline = c(p.border, Color(0xFFC8C4BE)),
        error = c(p.red, Color(0xFFB3261E)),
    )
    MaterialTheme(colorScheme = scheme, content = content)
}

fun statusColor(status: String): Color = when (status) {
    "working" -> Amber
    "blocked" -> Red
    "done" -> Green
    "idle" -> c(Pal.current.muted, Color(0xFF8A9099))
    else -> c(Pal.current.border, Color(0xFF5A6068))
}

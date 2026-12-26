package org.nigredo.aix.ui

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import org.nigredo.aix.AgentUsage
import org.nigredo.aix.Ctx
import org.nigredo.aix.Usage
import org.nigredo.aix.UsageBar

/** Bar colour by how much is used: accent, then amber from 75%, red from 90%. */
@Composable
fun usageColor(pct: Double): Color = when {
    pct >= 90 -> Red
    pct >= 75 -> Amber
    else -> MaterialTheme.colorScheme.primary
}

@Composable
fun Meter(pct: Double, height: Dp = 6.dp, modifier: Modifier = Modifier, color: Color = usageColor(pct)) {
    val frac = (pct / 100.0).coerceIn(0.0, 1.0).toFloat()
    Box(
        modifier.height(height).clip(RoundedCornerShape(height / 2))
            .background(MaterialTheme.colorScheme.onSurface.copy(alpha = 0.12f)),
    ) {
        if (frac > 0f) Box(Modifier.fillMaxHeight().fillMaxWidth(frac).clip(RoundedCornerShape(height / 2)).background(color))
    }
}

/** "1h 50m", "3d 12h", "12m" until an epoch-seconds time; "" when unknown. */
fun untilText(ts: Double?, nowMs: Long = System.currentTimeMillis()): String {
    if (ts == null || ts <= 0) return ""
    val s = (ts * 1000 - nowMs) / 1000
    return when {
        s <= 0 -> "now"
        s < 3600 -> "${(s / 60).toInt()}m"
        s < 86400 -> "${(s / 3600).toInt()}h ${((s % 3600) / 60).toInt()}m"
        else -> "${(s / 86400).toInt()}d ${((s % 86400) / 3600).toInt()}h"
    }
}

fun tokensText(n: Long): String = when {
    n >= 1_000_000 -> String.format("%.1fM", n / 1_000_000.0).replace(".0M", "M")
    n >= 1000 -> "${n / 1000}k"
    else -> "$n"
}

/**
 * Plan usage of every agent: 5-hour and weekly windows, extra credits.
 * Collapsed, one thin bar per window under each agent's name; expanded, a labelled row per
 * window with its reset time.
 */
@Composable
fun UsageCard(usage: Usage?, expanded: Boolean, onToggle: () -> Unit, onRefresh: () -> Unit) {
    // re-render the reset countdowns once a minute
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(Unit) { while (true) { delay(60_000); now = System.currentTimeMillis() } }
    Card(
        Modifier.fillMaxWidth().animateContentSize(),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
    ) {
        Column(Modifier.padding(start = 12.dp, end = 4.dp, top = 4.dp, bottom = 10.dp)) {
            Row(Modifier.fillMaxWidth().clickable(onClick = onToggle), verticalAlignment = Alignment.CenterVertically) {
                Text("Usage", style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.primary)
                Spacer(Modifier.weight(1f))
                if (expanded) IconButton(onClick = onRefresh) { Icon(Icons.Default.Refresh, "refresh usage", Modifier.size(20.dp)) }
                Icon(if (expanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore, if (expanded) "collapse" else "expand", Modifier.padding(12.dp).size(20.dp))
            }
            val agents = usage?.agents.orEmpty()
            if (agents.isEmpty()) {
                Text("waiting for the laptop…", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                return@Column
            }
            if (expanded) {
                Column(Modifier.padding(end = 8.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    agents.forEach { AgentUsageFull(it, now) }
                }
            } else {
                Row(Modifier.padding(end = 8.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    agents.forEach { AgentUsageCompact(it, Modifier.weight(1f)) }
                }
            }
        }
    }
}

private fun AgentUsage.visibleBars(): List<Pair<String, UsageBar>> =
    groups.flatMap { g -> g.bars.filter { !it.disabled }.map { g.name to it } }

@Composable
private fun AgentUsageCompact(a: AgentUsage, modifier: Modifier) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(3.dp)) {
        val bars = a.visibleBars()
        val top = bars.maxOfOrNull { it.second.used }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(a.label, style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
            Spacer(Modifier.width(4.dp))
            Text(
                if (!a.ok) "—" else top?.let { "${it.toInt()}%" } ?: "",
                style = MaterialTheme.typography.labelSmall,
                color = if (top != null) usageColor(top) else MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (a.ok) bars.forEach { (_, b) -> Meter(b.used, 4.dp, Modifier.fillMaxWidth()) }
        else Text(a.error ?: "unavailable", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun AgentUsageFull(a: AgentUsage, now: Long) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(a.label, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            if (a.stale) Text("  stale", style = MaterialTheme.typography.labelSmall, color = Amber)
            if (a.ok && now / 1000.0 - a.updated > 1800) {
                Text("  as of ${untilText(now / 1000.0 + (now / 1000.0 - a.updated), now)} ago", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        if (!a.ok) {
            Text(a.error ?: "unavailable", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            return@Column
        }
        a.groups.forEach { g ->
            if (g.name.isNotBlank()) Text(g.name, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            g.bars.forEach { b -> BarRow(b, now) }
        }
        a.credits?.let { c ->
            Row {
                Text("Extra credits", style = MaterialTheme.typography.labelMedium, modifier = Modifier.width(64.dp + 40.dp))
                Text(c.text + (if (c.note.isNotBlank()) " · ${c.note}" else ""), style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

@Composable
private fun BarRow(b: UsageBar, now: Long) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(b.label, style = MaterialTheme.typography.labelMedium, modifier = Modifier.width(64.dp), maxLines = 1)
        if (b.disabled) {
            Text("not in effect", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            return@Row
        }
        Meter(b.used, 8.dp, Modifier.weight(1f))
        Text("${b.used.toInt()}%", style = MaterialTheme.typography.labelMedium, color = usageColor(b.used), modifier = Modifier.width(44.dp).padding(start = 8.dp))
        Text(untilText(b.resets_at, now).let { if (it.isEmpty()) "" else "↻ $it" }, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.width(64.dp), maxLines = 1)
    }
}

/** Context window fill of one session: a thin bar and "34% · 68k / 200k". */
@Composable
fun ContextBar(ctx: Ctx, modifier: Modifier = Modifier) {
    val color = when {
        ctx.pct >= 90 -> Red
        ctx.pct >= 75 -> Amber
        else -> MaterialTheme.colorScheme.primary
    }
    Row(modifier, verticalAlignment = Alignment.CenterVertically) {
        Text("context", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Spacer(Modifier.width(8.dp))
        Meter(ctx.pct, 4.dp, Modifier.weight(1f), color)
        Spacer(Modifier.width(8.dp))
        Text(
            "${ctx.pct.toInt()}% · ${tokensText(ctx.used)} / ${tokensText(ctx.max)}",
            style = MaterialTheme.typography.labelSmall, color = if (ctx.pct >= 75) color else MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

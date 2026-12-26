package org.nigredo.aix

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

val json = Json {
    ignoreUnknownKeys = true
    explicitNulls = false
    coerceInputValues = true
}

@Serializable
data class Choice(
    val question: String = "",
    val options: List<String> = emptyList(),
    val selected: Int = 0,
    val hints: List<String> = emptyList(),
    val unparsed: Boolean = false,
    @SerialName("write_in") val writeIn: Int? = null,
)

@Serializable
data class LiveSession(
    val pane_id: String,
    val agent: String? = null,
    val sid: String? = null,
    val cwd: String? = null,
    val status: String = "unknown",
    val title: String? = null,
    val name: String? = null,
    val choice: Choice? = null,
    val ctx: Ctx? = null,
    val login: Login? = null,
) {
    val needsYou get() = status == "blocked" || login != null
    val busy get() = status == "working"
}

/** A sign-in screen on the agent's pane (OAuth URL, maybe a code box). */
@Serializable
data class Login(
    val url: String = "",
    val code: Boolean = false,
    val device_code: String? = null,
    val local: Boolean = false,
)

/** How full the session's context window is (aixd reads it from the transcript). */
@Serializable
data class Ctx(val used: Long = 0, val max: Long = 0, val pct: Double = 0.0, val model: String? = null)

@Serializable
data class UsageBar(
    val window: String = "",
    val label: String = "",
    val used: Double = 0.0,
    val resets_at: Double? = null,
    val disabled: Boolean = false,
)

@Serializable
data class UsageGroup(val name: String = "", val bars: List<UsageBar> = emptyList())

@Serializable
data class Credits(val text: String = "", val note: String = "", val enabled: Boolean = false)

/** One agent's plan usage (aixd/usage.py). */
@Serializable
data class AgentUsage(
    val agent: String = "",
    val label: String = "",
    val ok: Boolean = false,
    val error: String? = null,
    val stale: Boolean = false,
    val updated: Double = 0.0,
    val groups: List<UsageGroup> = emptyList(),
    val credits: Credits? = null,
)

@Serializable
data class Usage(val agents: List<AgentUsage> = emptyList())

@Serializable
data class HistItem(
    val agent: String,
    val id: String,
    val cwd: String? = null,
    val title: String = "",
    val updated: Double = 0.0,
    val preview: String = "",
    val live: LiveSession? = null,
)

@Serializable
data class SessionsResp(val live: List<LiveSession> = emptyList(), val history: List<HistItem> = emptyList())

@Serializable
data class AgentInfo(
    val label: String = "",
    val models: List<String> = emptyList(),
    val voice: String = "whisper",
    val installed: Boolean = true,
    val modes: List<String> = emptyList(),
    val efforts: List<String> = emptyList(),
)

@Serializable
data class HerdrStatus(val ok: Boolean = false, val error: String? = null)

@Serializable
data class Info(
    val version: String = "",
    val host: String = "",
    val agents: Map<String, AgentInfo> = emptyMap(),
    val roots: List<String> = emptyList(),
    val herdr: HerdrStatus = HerdrStatus(),
)

@Serializable
data class Img(val url: String, val mime: String = "")

/** One normalized transcript event (see aixd/transcripts.py). */
@Serializable
data class Ev(
    val k: String,
    val uid: String = "",
    val seq: Int = 0,
    val ts: String? = null,
    val text: String? = null,
    val name: String? = null,
    val input: String? = null,
    val diff: String? = null,
    val doc: String? = null,
    val ok: Boolean? = null,
    val img: Img? = null,
    val id: String? = null,
    val from: String? = null,
    val plan: List<Step>? = null,
)

/** One entry of the agent's step list (claude todos, codex plan, agy steps). */
@Serializable
data class Step(val title: String = "", val status: String = "pending")

@Serializable
data class History(val agent: String = "", val sid: String = "", val seq: Int = 0, val events: List<Ev> = emptyList(), val truncated: Boolean = false)

@Serializable
data class FsEntry(val name: String, val path: String, val dir: Boolean = true, val git: Boolean = false)

@Serializable
data class FsList(val path: String? = null, val parent: String? = null, val git: Boolean = false, val entries: List<FsEntry> = emptyList())

/** herdr's colour theme, resolved by aixd (/api/theme). Defaults = aix's own look. */
@Serializable
data class Palette(
    val bg: String = "#101114",
    val surface: String = "#16181c",
    val selection: String = "#22252b",
    val text: String = "#e8e8ea",
    val muted: String = "#a9adb5",
    val border: String = "#3a3e46",
    val accent: String = "#d97757",
    val red: String = "#e0605a",
    val green: String = "#4caf7a",
    val yellow: String = "#e5a93b",
)

@Serializable
data class ThemeResp(val name: String = "", val auto: Boolean = false, val dark: Palette = Palette(), val light: Palette = Palette())

@Serializable
data class SlashCmd(val name: String, val description: String = "", val aliases: List<String> = emptyList(), val source: String = "")

@Serializable
data class CommandsResp(val agent: String? = null, val commands: List<SlashCmd> = emptyList())

@Serializable
data class PairPayload(val aix: Int = 1, val url: String, val token: String)

fun agentLabel(a: String?): String = when (a) {
    "claude" -> "Claude"
    "codex" -> "Codex"
    "agy" -> "Antigravity"
    null -> "shell"
    else -> a
}

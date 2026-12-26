package org.nigredo.aix

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.add
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.util.concurrent.TimeUnit

class ApiError(val status: Int, val code: String, override val message: String) : Exception(message)

class Prefs(ctx: Context) {
    private val sp = ctx.getSharedPreferences("aix", Context.MODE_PRIVATE)
    var url: String
        get() = sp.getString("url", "") ?: ""
        set(v) = sp.edit().putString("url", v.trimEnd('/')).apply()
    var token: String
        get() = sp.getString("token", "") ?: ""
        set(v) = sp.edit().putString("token", v).apply()
    var themeJson: String
        get() = sp.getString("theme", "") ?: ""
        set(v) = sp.edit().putString("theme", v).apply()
    var stayConnected: Boolean
        get() = sp.getBoolean("stay", true)
        set(v) = sp.edit().putBoolean("stay", v).apply()
    var usageExpanded: Boolean
        get() = sp.getBoolean("usage_expanded", true)
        set(v) = sp.edit().putBoolean("usage_expanded", v).apply()
    val paired get() = url.isNotBlank() && token.isNotBlank()
}

class Api(private val prefs: Prefs) {
    val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(150, TimeUnit.SECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .addInterceptor { chain ->
            val req = chain.request()
            // only ever send the token to our own daemon
            val ours = prefs.url.isNotBlank() && req.url.toString().startsWith(prefs.url)
            chain.proceed(if (ours) req.newBuilder().header("Authorization", "Bearer ${prefs.token}").build() else req)
        }
        .build()

    val base get() = prefs.url

    fun abs(path: String) = if (path.startsWith("http")) path else base + path

    fun wsUrl(path: String) = abs(path).replaceFirst("https://", "wss://").replaceFirst("http://", "ws://")

    private suspend fun call(method: String, path: String, body: JsonObject? = null, raw: ByteArray? = null, ctype: String? = null): String =
        withContext(Dispatchers.IO) {
            val rb = when {
                raw != null -> raw.toRequestBody((ctype ?: "application/octet-stream").toMediaType())
                body != null -> body.toString().toRequestBody("application/json".toMediaType())
                method == "POST" -> "{}".toRequestBody("application/json".toMediaType())
                else -> null
            }
            val req = Request.Builder().url(abs(path)).method(method, rb).build()
            http.newCall(req).execute().use { r ->
                val text = r.body?.string() ?: ""
                if (!r.isSuccessful) {
                    val (code, msg) = try {
                        val o = json.parseToJsonElement(text).jsonObject
                        (o["error"]?.jsonPrimitive?.contentOrNull ?: "http_${r.code}") to (o["message"]?.jsonPrimitive?.contentOrNull ?: text)
                    } catch (_: Exception) {
                        "http_${r.code}" to text.ifBlank { r.message }
                    }
                    throw ApiError(r.code, code, msg)
                }
                text
            }
        }

    suspend fun info(): Info = json.decodeFromString(call("GET", "/api/info"))

    suspend fun theme(): String = call("GET", "/api/theme")

    suspend fun sessions(q: String = "", agent: String? = null): SessionsResp {
        val u = abs("/api/sessions").toHttpUrl().newBuilder().addQueryParameter("q", q)
        if (agent != null) u.addQueryParameter("agent", agent)
        return json.decodeFromString(call("GET", u.build().toString()))
    }

    suspend fun newSession(agent: String, cwd: String, model: String?): LiveSession =
        json.decodeFromString(call("POST", "/api/sessions", buildJsonObject {
            put("agent", agent); put("cwd", cwd); if (!model.isNullOrBlank()) put("model", model)
        }))

    suspend fun resume(agent: String, sid: String, force: Boolean = false): LiveSession =
        json.decodeFromString(call("POST", "/api/sessions/resume", buildJsonObject {
            put("agent", agent); put("sid", sid); put("force", force)
        }))

    suspend fun history(agent: String, sid: String, since: Int = 0): History =
        json.decodeFromString(call("GET", "/api/history/$agent/$sid?since=$since"))

    suspend fun prompt(pane: String, text: String) {
        call("POST", "/api/panes/$pane/prompt", buildJsonObject { put("text", text) })
    }

    suspend fun choose(pane: String, index: Int) {
        call("POST", "/api/panes/$pane/choose", buildJsonObject { put("index", index) })
    }

    suspend fun answer(pane: String, text: String) {
        call("POST", "/api/panes/$pane/answer", buildJsonObject { put("text", text) })
    }

    suspend fun login(pane: String, code: String) {
        call("POST", "/api/panes/$pane/login", buildJsonObject { put("code", code) })
    }

    suspend fun keys(pane: String, keys: List<String>) {
        call("POST", "/api/panes/$pane/keys", buildJsonObject { putJsonArray("keys") { keys.forEach { add(it) } } })
    }

    suspend fun close(pane: String) {
        call("POST", "/api/panes/$pane/close")
    }

    suspend fun screen(pane: String): String =
        json.parseToJsonElement(call("GET", "/api/panes/$pane/screen")).jsonObject["text"]?.jsonPrimitive?.contentOrNull ?: ""

    suspend fun commands(pane: String): List<SlashCmd> =
        json.decodeFromString<CommandsResp>(call("GET", "/api/panes/$pane/commands")).commands

    suspend fun upload(pane: String, data: ByteArray, mime: String): String =
        json.parseToJsonElement(call("POST", "/api/panes/$pane/upload", raw = data, ctype = mime)).jsonObject["path"]!!.jsonPrimitive.content

    suspend fun fs(path: String?): FsList {
        val u = abs("/api/fs").toHttpUrl().newBuilder()
        if (path != null) u.addQueryParameter("path", path)
        return json.decodeFromString(call("GET", u.build().toString()))
    }

    suspend fun mkdir(parent: String, name: String): String =
        json.parseToJsonElement(call("POST", "/api/fs/mkdir", buildJsonObject { put("parent", parent); put("name", name) }))
            .jsonObject["path"]!!.jsonPrimitive.content

    suspend fun transcribe(wav: ByteArray): String =
        json.parseToJsonElement(call("POST", "/api/transcribe", raw = wav, ctype = "audio/wav")).jsonObject["text"]?.jsonPrimitive?.contentOrNull ?: ""
}

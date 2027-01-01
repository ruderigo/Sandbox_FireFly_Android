package io.github.ruderigo.firefly.net

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/**
 * Settings > Check for updates (Nov 30): FireFly's newer release from GitHub, downloaded and
 * handed to Android's installer. Only when asked: nothing here runs by itself, and nothing is
 * sent but the request for the public list of releases.
 *
 * Two channels: stable (ruderigo/FireFly-Android) and beta (the sandbox's pre-releases).
 * What a check found is remembered ([available]), for the dot on the Settings tab and so the
 * Update button is still there after a restart. The APK is checked against the SHA-256 GitHub
 * lists for it, and must be FireFly signed with this app's key ([ApkCheck]); Android checks that
 * again. The app a Stump carries goes the same way ([checkedCopy]).
 */
object Updater {
    const val STABLE = "ruderigo/FireFly-Android"
    const val BETA = "ruderigo/Sandbox_FireFly_Android"

    data class Release(val version: String, val notes: String, val url: String, val size: Long, val sha256: String?) {
        fun json() = JSONObject().put("version", version).put("notes", notes).put("url", url).put("size", size)
            .put("sha256", sha256 ?: JSONObject.NULL).toString()
        companion object {
            fun from(s: String?): Release? = runCatching {
                val o = JSONObject(s ?: return null)
                Release(o.getString("version"), notesOf(o, "notes"), o.getString("url"), o.optLong("size", -1),
                    o.optString("sha256").takeIf { it.length == 64 })
            }.getOrNull()
        }
    }

    /** A release without notes has none: Android reads JSON's null as the word "null" (and we kept it, up to 0.8.14). */
    private fun notesOf(o: JSONObject, key: String): String =
        if (o.isNull(key)) "" else Versions.notes(o.optString(key))

    sealed class State {
        object Idle : State()
        object Checking : State()
        object UpToDate : State()
        data class Downloading(val done: Long, val total: Long) : State()
        data class Ready(val file: File) : State()
        /** why: "offline" (no answer from GitHub), "limit" (asked too often), "sum" (the file doesn't match),
         *  "not_ours" (not FireFly, or another key), or its text. */
        data class Failed(val why: String) : State()
    }

    private val _state = MutableStateFlow<State>(State.Idle)
    val state: StateFlow<State> = _state
    private val _available = MutableStateFlow<Release?>(null)
    /** A release newer than this app, found by the last check. */
    val available: StateFlow<Release?> = _available
    private val scope = CoroutineScope(Dispatchers.IO)
    private var job: Job? = null

    private fun prefs(ctx: Context) = ctx.getSharedPreferences("updates", Context.MODE_PRIVATE)
    private fun installed(ctx: Context) =
        runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName }.getOrNull() ?: "0"

    /** Beta builds? Until chosen: yes on a beta build, no on a stable one. */
    fun betas(ctx: Context) = prefs(ctx).getString("channel", null)?.let { it == "beta" } ?: Versions.isBeta(installed(ctx))

    fun setBetas(ctx: Context, on: Boolean) {
        prefs(ctx).edit().putString("channel", if (on) "beta" else "stable").apply()
        remember(ctx, null)                     // what was found belongs to the other channel
        _state.value = State.Idle
    }

    /** At start: what the last check found, unless this app has caught up with it since. */
    fun load(ctx: Context) {
        val r = Release.from(prefs(ctx).getString("available", null))
        if (r != null && Versions.newer(r.version, installed(ctx))) _available.value = r else remember(ctx, null)
        File(ctx.cacheDir, "updates").listFiles()?.forEach { f ->
            if (r == null || f.name != fileName(r)) f.delete()          // APKs of updates since installed
        }
    }

    private fun remember(ctx: Context, r: Release?) {
        _available.value = r
        prefs(ctx).edit().apply { if (r == null) remove("available") else putString("available", r.json()) }.apply()
    }

    private fun fileName(r: Release) = "FireFly-Android-${r.version}.apk"

    fun check(ctx: Context) {
        if (_state.value is State.Checking || _state.value is State.Downloading) return
        val app = ctx.applicationContext
        _state.value = State.Checking
        job = scope.launch {
            _state.value = try {
                val found = latest(if (betas(app)) BETA else STABLE, betas(app))
                if (found != null && Versions.newer(found.version, installed(app))) {
                    remember(app, found); State.Idle
                } else {
                    remember(app, null); State.UpToDate
                }
            } catch (e: Limited) {
                State.Failed("limit")
            } catch (e: Exception) {
                State.Failed("offline")
            }
        }
    }

    private class Limited : Exception()

    private fun latest(repo: String, betas: Boolean): Release? {
        val c = (URL("https://api.github.com/repos/$repo/releases?per_page=40").openConnection() as HttpURLConnection).apply {
            connectTimeout = 10000; readTimeout = 15000
            setRequestProperty("Accept", "application/vnd.github+json")
            setRequestProperty("User-Agent", "FireFly-Android")
        }
        try {
            if (c.responseCode == 403 || c.responseCode == 429) throw Limited()
            if (c.responseCode != 200) throw java.io.IOException("HTTP ${c.responseCode}")
            val all = JSONArray(c.inputStream.bufferedReader().readText())
            val rows = (0 until all.length()).map { all.getJSONObject(it) }
            fun apk(o: JSONObject): JSONObject? {
                val a = o.optJSONArray("assets") ?: return null
                return (0 until a.length()).map { a.getJSONObject(it) }.firstOrNull { it.optString("name").endsWith(".apk") }
            }
            val i = Versions.pick(rows.map {
                Versions.Listed(it.optString("tag_name"), it.optBoolean("draft"), it.optBoolean("prerelease"), apk(it) != null)
            }, betas)
            if (i < 0) return null
            val o = rows[i]; val a = apk(o)!!
            return Release(o.optString("tag_name").removePrefix("v"), notesOf(o, "body"),
                a.getString("browser_download_url"), a.optLong("size", -1),
                a.optString("digest").removePrefix("sha256:").takeIf { it.length == 64 })
        } finally {
            c.disconnect()
        }
    }

    fun download(ctx: Context) {
        val r = _available.value ?: return
        if (_state.value is State.Downloading) return
        val app = ctx.applicationContext
        _state.value = State.Downloading(0, r.size)
        job = scope.launch {
            val dir = File(app.cacheDir, "updates").apply { mkdirs() }
            val out = File(dir, fileName(r))
            val part = File(dir, out.name + ".part")
            _state.value = try {
                val sum = MessageDigest.getInstance("SHA-256")
                val c = (URL(r.url).openConnection() as HttpURLConnection).apply {
                    connectTimeout = 10000; readTimeout = 30000; instanceFollowRedirects = true
                    setRequestProperty("User-Agent", "FireFly-Android")
                }
                try {
                    if (c.responseCode != 200) throw java.io.IOException("HTTP ${c.responseCode}")
                    val total = if (r.size > 0) r.size else c.contentLengthLong
                    c.inputStream.use { input -> part.outputStream().use { o ->
                        val buf = ByteArray(64 * 1024); var done = 0L; var shown = 0L
                        while (true) {
                            val n = input.read(buf); if (n < 0) break
                            o.write(buf, 0, n); sum.update(buf, 0, n); done += n
                            if (done - shown > 256 * 1024) { shown = done; _state.value = State.Downloading(done, total) }
                        }
                    } }
                } finally {
                    c.disconnect()
                }
                val hex = sum.digest().joinToString("") { "%02x".format(it) }
                if (r.sha256 != null && !hex.equals(r.sha256, ignoreCase = true)) {
                    part.delete(); State.Failed("sum")
                } else {
                    out.delete(); part.renameTo(out)
                    if (ApkCheck.of(app, out) == ApkCheck.Result.OTHER) { out.delete(); State.Failed("not_ours") }
                    else State.Ready(out)
                }
            } catch (e: Exception) {
                part.delete(); State.Failed("offline")
            }
        }
    }

    /**
     * The app a Stump carries, saved at [from]: a copy of it in FireFly's own storage, checked there to
     * be FireFly signed with this app's key. That copy is the one to [install], not the saved file,
     * which others can change. -> null when it isn't ours. Throws when [from] can't be read.
     */
    fun checkedCopy(ctx: Context, from: Uri): File? {
        val out = File(File(ctx.cacheDir, "updates").apply { mkdirs() }, "from-a-stump.apk")
        (ctx.contentResolver.openInputStream(from) ?: throw java.io.IOException("nothing there"))
            .use { i -> out.outputStream().use { o -> i.copyTo(o) } }
        if (ApkCheck.of(ctx, out) == ApkCheck.Result.OURS) return out
        out.delete()
        return null
    }

    /** Android's installer, once the user has allowed FireFly to install apps (asked once:
     *  then tap Install again). */
    fun install(ctx: Context, apk: File) {
        if (Build.VERSION.SDK_INT >= 26 && !ctx.packageManager.canRequestPackageInstalls()) {
            ctx.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + ctx.packageName))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            return
        }
        val uri = FileProvider.getUriForFile(ctx, ctx.packageName + ".updates", apk)
        runCatching {
            ctx.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK))
        }
    }
}

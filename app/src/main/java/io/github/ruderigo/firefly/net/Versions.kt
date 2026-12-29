package io.github.ruderigo.firefly.net

/**
 * FireFly's version names, compared: "0.7.0-beta.91", "v0.6.4" (a tag), "0.6.4".
 * By X.Y.Z first; at the same X.Y.Z a stable release is newer than its betas, and betas
 * go by their number. Plain Kotlin (no Android): tested in VersionsTest.
 */
object Versions {
    private val RE = Regex("""^v?(\d+)\.(\d+)\.(\d+)(?:-beta\.(\d+))?$""")

    /** [x, y, z, 1 if stable else 0, beta number], or null if it isn't one of ours. */
    fun parse(name: String?): List<Int>? {
        val m = RE.find(name?.trim() ?: return null) ?: return null
        val (x, y, z, beta) = m.destructured
        return listOf(x.toInt(), y.toInt(), z.toInt(), if (beta.isEmpty()) 1 else 0, beta.toIntOrNull() ?: 0)
    }

    fun compare(a: String?, b: String?): Int {
        val pa = parse(a) ?: return if (parse(b) == null) 0 else -1
        val pb = parse(b) ?: return 1
        for (i in pa.indices) if (pa[i] != pb[i]) return pa[i].compareTo(pb[i])
        return 0
    }

    fun newer(candidate: String?, than: String?) = parse(candidate) != null && compare(candidate, than) > 0

    fun isBeta(name: String?) = parse(name)?.get(3) == 0

    /** What a release says of itself, short enough for the screen: whole lines, and never the word "null". */
    fun notes(text: String, most: Int = 1200): String {
        val t = text.replace("\r\n", "\n").trim()
        if (t == "null" || t.length <= most) return if (t == "null") "" else t
        return t.take(most).substringBeforeLast("\n").trimEnd() + "\n…"
    }

    /** A release as GitHub lists it, reduced to what choosing needs. */
    data class Listed(val tag: String, val draft: Boolean, val prerelease: Boolean, val apk: Boolean)

    /**
     * The release to offer from a repository's list: the highest version that has an APK and
     * isn't a draft; pre-releases only when [betas]. Not the first in the list: GitHub orders
     * by creation, and a re-published old build would come first. -> its index, or -1.
     */
    fun pick(list: List<Listed>, betas: Boolean): Int {
        var best = -1
        list.forEachIndexed { i, r ->
            if (r.draft || !r.apk || parse(r.tag) == null) return@forEachIndexed
            if (!betas && (r.prerelease || isBeta(r.tag))) return@forEachIndexed
            if (best < 0 || compare(r.tag, list[best].tag) > 0) best = i
        }
        return best
    }
}

package io.github.ruderigo.firefly.net

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.net.SocketTimeoutException

/** The most an answer may be. A Stump's longest, a poll with every voice note it can hold, fits. */
internal const val ANSWER_MAX = 4 * 1024 * 1024
/** ...and why something failed: a sentence, or a small page. */
internal const val ERROR_MAX = 64 * 1024

/** An answer longer than FireFly takes: none of it is kept. (The engine knows these words: net_reason.) */
class TooLong : IOException("the answer is too long")

/**
 * The whole answer, if it's [max] bytes at most and comes within [forMs]: what answers can't fill
 * the phone's memory, nor keep FireFly reading for ever. Longer: [TooLong], or with [cut] only its
 * beginning.
 */
internal fun InputStream.readUpTo(max: Int, forMs: Long, cut: Boolean = false): ByteArray {
    val end = System.nanoTime() + forMs * 1_000_000
    val out = ByteArrayOutputStream()
    val buf = ByteArray(16 * 1024)
    while (true) {
        val n = read(buf)
        if (n < 0) return out.toByteArray()
        if (out.size() + n > max) {
            if (!cut) throw TooLong()
            out.write(buf, 0, max - out.size())
            return out.toByteArray()
        }
        out.write(buf, 0, n)
        if (System.nanoTime() > end) throw SocketTimeoutException("timed out")
    }
}

package io.github.ruderigo.firefly.net

import java.io.ByteArrayInputStream
import java.io.IOException
import java.io.InputStream
import java.net.SocketTimeoutException
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** readUpTo: how much of an answer FireFly reads, and for how long. */
class BoundedTest {
    private fun bytes(n: Int) = ByteArray(n) { (it % 251).toByte() }

    @Test fun anOrdinaryAnswerIsWhole() {
        for (n in intArrayOf(0, 1, 16 * 1024, 100_000)) assertArrayEquals(bytes(n), ByteArrayInputStream(bytes(n)).readUpTo(100_000, 1000))
    }

    @Test fun aLongerOneIsRefusedAndSaysWhy() {
        val e = runCatching { ByteArrayInputStream(bytes(100_001)).readUpTo(100_000, 1000) }.exceptionOrNull()
        assertTrue(e is TooLong)
        assertEquals("the answer is too long", e!!.message)         // the engine's net_reason knows these words
    }

    @Test fun aReasonIsCutShortInstead() {
        assertArrayEquals(bytes(500).copyOf(100), ByteArrayInputStream(bytes(500)).readUpTo(100, 1000, cut = true))
        assertArrayEquals(bytes(50), ByteArrayInputStream(bytes(50)).readUpTo(100, 1000, cut = true))
    }

    @Test fun itStopsAfterAWhile() {
        val slow = object : InputStream() {
            override fun read(): Int { Thread.sleep(20); return 1 }
            override fun read(b: ByteArray, off: Int, len: Int): Int { b[off] = read().toByte(); return 1 }
        }
        val t = System.nanoTime()
        val e = runCatching { slow.readUpTo(1000, 200) }.exceptionOrNull()
        assertTrue(e is SocketTimeoutException && e is IOException)
        assertTrue((System.nanoTime() - t) / 1_000_000 < 5000)
    }

    @Test fun aStumpsLongestPollFits() {
        // Every voice note a Stump can hold (2 MB), in base64, and a full room.
        assertTrue(2_000_000 * 4 / 3 + 60 * 8 * 1024 < ANSWER_MAX)
    }
}

package io.github.ruderigo.firefly.ui

import org.junit.Assert.assertEquals
import org.junit.Test

/** Back from a Stump DM lands on the DM list, not the room (Dec 4). */
class StumpNavTest {
    @Test fun returnsToMarkedTabThenResets() {
        val node = "mesh:" + "aa".repeat(16)
        // A node entered afresh starts at the room.
        assertEquals("room", StumpNav.takeReturn(node))
        // Opening a DM from the DM tab: back lands on the DM list, once.
        StumpNav.markReturn(node, "dm")
        assertEquals("dm", StumpNav.takeReturn(node))
        // Nothing left over: re-entering the node later opens on the room.
        assertEquals("room", StumpNav.takeReturn(node))
    }

    @Test fun eachNodeIsOnItsOwn() {
        val a = "key-a"; val b = "key-b"
        StumpNav.markReturn(a, "dm")
        assertEquals("room", StumpNav.takeReturn(b))   // b was never marked
        assertEquals("dm", StumpNav.takeReturn(a))
    }
}

package io.github.ruderigo.firefly.net

import io.github.ruderigo.firefly.net.Versions.Listed
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** The in-app update's choice of what's newer (Settings > Check for updates). */
class VersionsTest {
    @Test fun order() {
        assertTrue(Versions.newer("v0.7.0-beta.91", "0.6.9-beta.91"))
        assertTrue(Versions.newer("0.6.9-beta.92", "0.6.9-beta.91"))
        assertTrue("0.6.10 is after 0.6.9", Versions.newer("0.6.10-beta.91", "0.6.9-beta.91"))
        assertTrue("a stable release is newer than its own betas", Versions.newer("v0.6.4", "0.6.4-beta.88"))
        assertFalse("an older stable isn't newer than a later beta", Versions.newer("v0.6.4", "0.6.9-beta.91"))
        assertFalse("the same version isn't newer", Versions.newer("v0.6.9-beta.91", "0.6.9-beta.91"))
        assertFalse("not one of ours", Versions.newer("nightly", "0.6.9-beta.91"))
        assertFalse(Versions.newer(null, "0.6.9-beta.91"))
        assertEquals(0, Versions.compare("v0.6.4", "0.6.4"))
    }

    @Test fun pick() {
        val list = listOf(
            Listed("v0.6.1-beta.69", draft = false, prerelease = true, apk = true),      // re-published: first in GitHub's list
            Listed("v0.6.9-beta.91", draft = false, prerelease = true, apk = true),
            Listed("v0.7.0-beta.91", draft = false, prerelease = true, apk = true),
            Listed("v0.7.1-beta.91", draft = true, prerelease = true, apk = true),       // a draft: not out yet
            Listed("v0.7.2-beta.91", draft = false, prerelease = true, apk = false),     // its APK isn't attached yet
            Listed("v0.6.4", draft = false, prerelease = false, apk = true),
            Listed("screenshots", draft = false, prerelease = false, apk = true))
        assertEquals("betas: the highest with an APK, not the first listed", 2, Versions.pick(list, betas = true))
        assertEquals("stable: no pre-releases", 5, Versions.pick(list, betas = false))
        assertEquals(-1, Versions.pick(list.filter { it.prerelease }, betas = false))
        assertEquals(-1, Versions.pick(emptyList(), betas = true))
        // A beta tag someone forgot to mark as a pre-release still isn't a stable release.
        assertEquals(-1, Versions.pick(listOf(Listed("v0.7.0-beta.91", false, false, true)), betas = false))
    }

    @Test fun notes() {
        assertEquals("no notes, as an older FireFly kept them", "", Versions.notes("null"))
        assertEquals("", Versions.notes("  "))
        assertEquals("• One\n• Two", Versions.notes("• One\r\n• Two\n"))
        assertEquals("cut at a whole line", "• One\n…", Versions.notes("• One\n• Two is longer", most = 12))
    }
}

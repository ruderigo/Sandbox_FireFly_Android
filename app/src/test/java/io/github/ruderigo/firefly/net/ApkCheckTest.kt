package io.github.ruderigo.firefly.net

import io.github.ruderigo.firefly.net.ApkCheck.Result
import io.github.ruderigo.firefly.net.ApkCheck.Signed
import org.junit.Assert.assertEquals
import org.junit.Test

/** ApkCheck.compare: which files are handed to Android's installer. */
class ApkCheckTest {
    private val here = Signed("io.github.ruderigo.firefly", setOf("aa"))
    private fun file(name: String?, vararg by: String) = ApkCheck.compare(here, Signed(name, by.toSet()))

    @Test fun fireflyWithTheSameKey() = assertEquals(Result.OURS, file(here.name, "aa"))
    @Test fun fireflyWithAnotherKey() = assertEquals(Result.OTHER, file(here.name, "bb"))
    @Test fun fireflyWithOneKeyMore() = assertEquals(Result.OTHER, file(here.name, "aa", "bb"))
    @Test fun anotherApp() = assertEquals(Result.OTHER, file("org.example.other", "aa"))
    @Test fun anotherAppUnread() = assertEquals(Result.OTHER, file("org.example.other"))
    @Test fun notAnApp() = assertEquals(Result.UNKNOWN, ApkCheck.compare(here, null))
    @Test fun signatureUnread() = assertEquals(Result.UNKNOWN, file(here.name))
    @Test fun ourOwnUnread() = assertEquals(Result.UNKNOWN, ApkCheck.compare(Signed(here.name, emptySet()), Signed(here.name, emptySet())))
}

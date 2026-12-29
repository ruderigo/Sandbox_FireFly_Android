package io.github.ruderigo.firefly.ui

import org.junit.Assert.assertEquals
import org.junit.Test

/** The engine's sentences, found and shown in the phone's language (Said.kt). */
class SentencesTest {
    private val sentences = Sentences(listOf(
        "not sent: %1\$s" to "non envoyé : %1\$s",
        "not sent: the Stump is busy" to "non envoyé : la Bûche est occupée",
        "their key changed" to "sa clé a changé",
        "no answer" to "pas de réponse",
        "no one here is called %1\$s" to "personne ici ne s'appelle %1\$s",
        "found %1\$s at its new address (%2\$s)" to "à %2\$s : %1\$s",
        "the RNode reports %1\$s MHz, not the %2\$s MHz asked" to "%1\$s MHz au lieu de %2\$s",
        "the RNode reports %1\$s MHz, not the %2\$s MHz asked. Restart it" to "%1\$s MHz au lieu de %2\$s. Redémarrez-le",
    ))
    private fun say(t: String) = sentences.translate(t)

    @Test fun whole() = assertEquals("sa clé a changé", say("their key changed"))
    @Test fun withAName() = assertEquals("personne ici ne s'appelle Zoé", say("no one here is called Zoé"))
    @Test fun inAnotherOrder() = assertEquals("à http://10.0.0.4 : LaBuche", say("found LaBuche at its new address (http://10.0.0.4)"))
    @Test fun aSentenceInsideAnother() = assertEquals("non envoyé : sa clé a changé", say("not sent: their key changed"))
    @Test fun theMostPreciseOne() {
        assertEquals("non envoyé : la Bûche est occupée", say("not sent: the Stump is busy"))
        assertEquals("868.100 MHz au lieu de 915.000. Redémarrez-le", say("the RNode reports 868.100 MHz, not the 915.000 MHz asked. Restart it"))
        assertEquals("868.100 MHz au lieu de 915.000", say("the RNode reports 868.100 MHz, not the 915.000 MHz asked"))
    }
    @Test fun aNameIsNeverTranslated() = assertEquals("personne ici ne s'appelle no answer", say("no one here is called no answer"))
    @Test fun signsInANameStayAsTheyAre() = assertEquals("personne ici ne s'appelle a\$1\\b", say("no one here is called a\$1\\b"))
    @Test fun aStumpsOwnWords() {
        assertEquals("✗ salon complet", say("✗ salon complet"))
        assertEquals("non envoyé : salon complet", say("not sent: salon complet"))
        assertEquals("", say(""))
    }
}

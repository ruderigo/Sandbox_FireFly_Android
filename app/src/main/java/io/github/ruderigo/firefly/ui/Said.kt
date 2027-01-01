package io.github.ruderigo.firefly.ui

import android.content.Context
import android.content.res.Configuration
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import io.github.ruderigo.firefly.R
import java.util.Locale

/**
 * What the engine says, in the phone's language.
 *
 * The engine writes why a message failed, or why a Stump doesn't answer, in English, and keeps it with
 * the message. The same sentence is among the app's English texts (said_*): it's looked up there, and the
 * phone's language is shown. What isn't found is shown as it is: a Stump answers in its own words.
 * engine-tests/run_sentences.py checks that every sentence of the engine is here, in the three languages.
 */
object Said {
    private val IDS = intArrayOf(
        R.string.said_not_sent, R.string.said_not_whole, R.string.said_closed_delivery, R.string.said_closed_confirm,
        R.string.said_unknown_peer, R.string.said_too_large_pn, R.string.said_no_key, R.string.said_retry_pn,
        R.string.said_not_delivered, R.string.said_found_address, R.string.said_no_answer, R.string.said_hex_address,
        R.string.said_hex_node, R.string.said_not_identity_file, R.string.said_not_identity,
        R.string.said_code_mismatch, R.string.said_not_address, R.string.said_stump_or_person,
        R.string.said_address_blocked, R.string.said_own_address, R.string.said_not_a_stump, R.string.said_not_a_chat,
        R.string.said_no_wifi_answer, R.string.said_who_no_answer, R.string.said_key_not_asked,
        R.string.said_seal_shorter, R.string.said_seal_shorter_voice, R.string.said_lora_shorter_voice,
        R.string.said_lora_shorter_unsent, R.string.said_their_stump_silent, R.string.said_voice_too_fast,
        R.string.said_too_fast, R.string.said_nobody_called, R.string.said_verified_only, R.string.said_key_signature,
        R.string.said_no_way, R.string.said_name_taken, R.string.said_stump_forged_quiet, R.string.said_stump_forged,
        R.string.said_stump_older,
        R.string.said_other_stump_looking, R.string.said_other_stump, R.string.said_stump_silent,
        R.string.said_stump_silent_lora, R.string.said_stump_no_answer, R.string.said_node_no_answer,
        R.string.said_not_reached, R.string.said_in_room, R.string.said_node_refused, R.string.said_signature_refused,
        R.string.said_not_introduced, R.string.said_introduce_first, R.string.said_no_chat, R.string.said_too_large,
        R.string.said_stump_busy, R.string.said_send_failed_http, R.string.said_no_voice_lora,
        R.string.said_not_sealed, R.string.said_key_changed, R.string.said_stump_declined, R.string.said_net_refused,
        R.string.said_net_no_device, R.string.said_net_unreachable, R.string.said_net_timeout,
        R.string.said_net_no_name, R.string.said_net_cleartext, R.string.said_net_too_long,
        R.string.said_sync_idle, R.string.said_sync_finding,
        R.string.said_sync_connecting, R.string.said_sync_connected, R.string.said_sync_requesting,
        R.string.said_sync_receiving, R.string.said_sync_received, R.string.said_sync_done,
        R.string.said_sync_no_path, R.string.said_sync_link_failed, R.string.said_sync_transfer_failed,
        R.string.said_sync_identity, R.string.said_sync_no_access, R.string.said_sync_failed,
        R.string.said_sync_no_node, R.string.said_radio_switching, R.string.said_radio_removed,
        R.string.said_radio_lost, R.string.said_radio_retuning, R.string.said_radio_plug,
        R.string.said_radio_none_answered, R.string.said_radio_bluetooth, R.string.said_radio_asking,
        R.string.said_radio_firmware, R.string.said_radio_other_freq_help, R.string.said_radio_refused,
        R.string.said_radio_unconfirmed, R.string.said_radio_other_freq, R.string.said_radio_bandwidth,
        R.string.said_radio_sf, R.string.said_file_image, R.string.said_file_voice, R.string.said_file_file,
        R.string.said_file_location, R.string.said_file_message,
    )

    @Volatile private var kept: Pair<Locale, Sentences>? = null     // the last language's, ready to use

    fun of(ctx: Context, text: String): String {
        val now = ctx.resources.configuration.locales[0]
        val sentences = kept?.takeIf { it.first == now }?.second ?: run {
            val english = ctx.createConfigurationContext(Configuration(ctx.resources.configuration).apply { setLocale(Locale.ENGLISH) })
            Sentences(IDS.map { english.getString(it) to ctx.getString(it) }).also { kept = now to it }
        }
        return sentences.translate(text)
    }
}

/** The engine's `text` in the phone's language. */
@Composable
fun said(text: String): String {
    val ctx = LocalContext.current
    return remember(text, LocalConfiguration.current) { Said.of(ctx, text) }
}

/** Why a private message wasn't sent. The engine's reason may say "not sent" itself: once is enough. */
@Composable
fun whyNotSent(reason: String): String =
    if (reason.startsWith("not sent")) said(reason) else stringResource(R.string.dm_failed, said(reason))

/**
 * Finding a sentence among known ones, (English, the phone's language), with the names and numbers in
 * it. No Android: tested in SentencesTest.
 */
class Sentences(texts: List<Pair<String, String>>) {
    private class Shape(val english: Regex, val local: String, val introduces: Boolean)

    private val whole = texts.toMap()
    // The most precise first: "the RNode reports ... Restart it" before the same without its end.
    private val shapes = texts.filter { HOLE.containsMatchIn(it.first) }.sortedByDescending { it.first.length }.map { (english, local) ->
        Shape(Regex(english.split(HOLE).joinToString("(.+?)") { Regex.escape(it) }, RegexOption.DOT_MATCHES_ALL), local,
            english.endsWith(": %1\$s"))
    }

    fun translate(text: String): String {
        whole[text]?.let { return it }
        for (s in shapes) {
            val m = s.english.matchEntire(text) ?: continue
            return HOLE.replace(s.local) { hole ->
                val v = m.groupValues[hole.groupValues[1].toInt()]
                // What follows "not sent: " is a sentence too; a name or a number stays as it is.
                if (s.introduces) translate(v) else v
            }
        }
        return text
    }

    private companion object {
        val HOLE = Regex("%(\\d)[$]s")
    }
}

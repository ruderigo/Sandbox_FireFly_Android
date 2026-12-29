package io.github.ruderigo.firefly.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.pulltorefresh.PullToRefreshDefaults
import androidx.compose.material3.pulltorefresh.rememberPullToRefreshState
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.ruderigo.firefly.R
import io.github.ruderigo.firefly.engine.nameText
import io.github.ruderigo.firefly.engine.Engine
import io.github.ruderigo.firefly.audio.Codec2
import io.github.ruderigo.firefly.audio.VoiceBubble
import io.github.ruderigo.firefly.audio.VoiceEncoder
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import io.github.ruderigo.firefly.engine.EngineService
import androidx.compose.ui.platform.LocalContext
import androidx.core.app.NotificationManagerCompat
import io.github.ruderigo.firefly.engine.objects
import org.json.JSONObject

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatsScreen(go: (Route) -> Unit) {
    val convs = engineData(emptyList<JSONObject>()) { Engine.arr("conversations").objects() }
    val peers = engineData(emptyList<JSONObject>()) { Engine.arr("peers").objects() }
    var adding by remember { mutableStateOf(false) }
    val ctx = LocalContext.current
    // The "+ person" button opens this: scan a QR (a Stump's /address page, another app's) or
    // type an address. AddressIntake decides where it goes — a person's opens a chat, a Stump's
    // joins the Stumps list.
    if (adding) AddPersonPopup(onDismiss = { adding = false })
    val talking = convs.map { it.optString("peer") }.toSet()
    var deleting by remember { mutableStateOf<JSONObject?>(null) }
    var forgetting by remember { mutableStateOf<JSONObject?>(null) }
    var choosing by remember { mutableStateOf<Pair<JSONObject, Boolean>?>(null) }     // person, has a conversation
    var blocking by remember { mutableStateOf<Pair<String, String>?>(null) }          // address, name
    choosing?.let { (p, conv) ->
        val hash = p.optString(if (conv) "peer" else "hash")
        val who = p.nameText().ifBlank { shortHash(hash) }
        PersonActions(who, onDismiss = { choosing = null },
            onDelete = { if (conv) deleting = p else forgetting = p; choosing = null },
            onBlock = { blocking = hash to who; choosing = null }, address = hash)
    }
    blocking?.let { (hash, who) ->
        ConfirmBlock(who, onDismiss = { blocking = null }) {
            Engine.fire("block", hash)
            NotificationManagerCompat.from(ctx).cancel(EngineService.notificationTag(hash))
            blocking = null
        }
    }
    forgetting?.let { p ->
        val who = p.nameText().ifBlank { shortHash(p.optString("hash")) }
        ConfirmDialog(stringResource(R.string.forget_peer_title, who), stringResource(R.string.forget_peer_text),
            stringResource(R.string.stump_remove), onDismiss = { forgetting = null }, onConfirm = {
                Engine.fire("delete_conversation", p.optString("hash")); forgetting = null
            })
    }
    deleting?.let { c ->
        val who = c.nameText().ifBlank { shortHash(c.optString("peer")) }
        ConfirmDialog(stringResource(R.string.delete_conv_title), stringResource(R.string.delete_conv_text, who),
            stringResource(R.string.delete), onDismiss = { deleting = null }, onConfirm = {
                Engine.fire("delete_conversation", c.optString("peer"))
                NotificationManagerCompat.from(ctx).cancel(EngineService.notificationTag(c.optString("peer")))
                deleting = null
            })
    }

    // Pulled down (Nov 28): the Local network link looks for the Wi-Fi again and FireFly
    // announces, for when the list seems behind. No note: the status lights say what's up.
    val scope = rememberCoroutineScope()
    var refreshing by remember { mutableStateOf(false) }
    val pull = rememberPullToRefreshState()
    PullToRefreshBox(refreshing, onRefresh = {
        refreshing = true
        scope.launch { runCatching { Engine.obj("refresh_network") }; refreshing = false }
    }, Modifier.fillMaxSize(), state = pull, indicator = {
        PullToRefreshDefaults.Indicator(state = pull, isRefreshing = refreshing, modifier = Modifier.align(Alignment.TopCenter),
            containerColor = Amber.Panel, color = Amber.Ember)
    }) {
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 96.dp)) {     // room for the + button
            item { ScreenTitle(stringResource(R.string.tab_chats), stringResource(R.string.conversations)) }
            if (convs.isEmpty()) item { Empty(stringResource(R.string.no_conversations)) }
            items(convs, key = { it.optString("peer") }) { c ->
                val unread = c.optInt("unread")
                Row(Modifier.fillMaxWidth().rowPress(onClick = { go(Route.Chat(c.optString("peer"))) }, onLongClick = { choosing = c to true }),
                    verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(c.nameText().ifBlank { shortHash(c.optString("peer")) }, style = MaterialTheme.typography.titleMedium,
                            maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text((if (c.optInt("outgoing") == 1) stateGlyph(c.optString("state")) + " " else "") +
                            (if (!c.isNull("audio_mode")) "▶ " + stringResource(R.string.voice_note) else c.optString("content")),
                            style = MaterialTheme.typography.bodyMedium.copy(color = Amber.Muted), maxLines = 1, overflow = TextOverflow.Ellipsis)
                        if (c.optString("who") == "asking") Text(stringResource(R.string.chat_who_short), style = MaterialTheme.typography.labelSmall)
                    }
                    Column(horizontalAlignment = Alignment.End) {
                        Text(clock(c.optDouble("ts")), style = MaterialTheme.typography.labelSmall)
                        if (unread > 0) Text("$unread", modifier = Modifier.padding(top = 4.dp).clip(Small).background(Amber.Ember)
                            .padding(horizontal = 6.dp), style = MaterialTheme.typography.labelMedium.copy(color = Amber.Background))
                    }
                }
            }
            val nearby = peers.filter { it.optString("hash") !in talking }
            if (nearby.isNotEmpty()) item {
                Text(stringResource(R.string.heard_nearby), style = MaterialTheme.typography.titleSmall, modifier = Modifier.padding(12.dp))
            }
            items(nearby, key = { "p" + it.optString("hash") }) { p ->
                Row(Modifier.fillMaxWidth().rowPress(onClick = { go(Route.Chat(p.optString("hash"))) }, onLongClick = { choosing = p to false })) {
                    Text(p.nameText().ifBlank { shortHash(p.optString("hash")) }, style = MaterialTheme.typography.bodyLarge,
                        modifier = Modifier.weight(1f), maxLines = 1)
                    Text(hopsLabel(p), style = MaterialTheme.typography.labelSmall)
                }
            }
        }
        // Adding a person: the "+ person" button, bottom right (matches Stumps' "+ 🪵").
        PersonFab { adding = true }
    }
}

@Composable
fun hopsLabel(p: JSONObject): String = if (p.isNull("hops")) "" else
    stringResource(R.string.hops, p.optInt("hops"))

/**
 * The "+ person" button › add someone: their QR code (a Stump's /address page, any LXMF app's)
 * or their address typed. AddressIntake decides where it lands — a person opens a chat, a Stump
 * joins the Stumps list.
 */
@Composable
fun AddPersonPopup(onDismiss: () -> Unit) {
    val ctx = LocalContext.current
    var typed by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    fun submit(text: String) { AddressIntake.submit(text); onDismiss() }
    val scanQr = rememberQrScan { contents ->
        if (contents == null) error = ctx.getString(R.string.scan_none) else submit(contents)
    }
    androidx.compose.material3.AlertDialog(
        onDismissRequest = onDismiss, containerColor = Amber.Panel, shape = Large,
        title = { Text(stringResource(R.string.add_person_title), style = MaterialTheme.typography.titleMedium) },
        text = {
            Column {
                Text(stringResource(R.string.add_person_help), style = MaterialTheme.typography.bodySmall)
                Spacer(Modifier.height(10.dp))
                Button(stringResource(R.string.scan_qr)) { error = null; scanQr() }
                Spacer(Modifier.height(10.dp))
                Field(typed, { typed = it; error = null }, Modifier.fillMaxWidth(),
                    hint = stringResource(R.string.address_hint), mono = true,
                    onDone = { if (typed.isNotBlank()) submit(typed) })
                error?.let { Note(it, error = true) }
            }
        },
        confirmButton = {
            TextLink(stringResource(R.string.open_chat)) { if (typed.isNotBlank()) submit(typed) }
        },
        dismissButton = {
            Text(stringResource(R.string.cancel), modifier = Modifier.clip(Small).clickable { onDismiss() }.padding(10.dp),
                style = MaterialTheme.typography.labelLarge.copy(color = Amber.Muted))
        })
}

@Composable
fun ConversationScreen(peer: String, back: () -> Unit, go: (Route) -> Unit = {}) {
    val info = engineData(JSONObject(), peer) { Engine.obj("peer", peer) }
    // This address turned out to be a Stump's (its beacon came in): it belongs in Stumps.
    val stumpKey = engineData("", peer) { kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { Engine.call("peer_stump", peer) } }
    val msgs = engineData(emptyList<JSONObject>(), peer) { Engine.arr("messages", peer).objects() }
    // Are they at a Stump? While it's being asked nothing is written here: their conversation is there.
    val who = engineData(JSONObject(), peer) { kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { Engine.obj("peer_who", peer) } }
    val whoState = who.optString("state")
    LaunchedEffect(peer) { Engine.fire("peer_opened", peer) }
    LaunchedEffect(whoState) {
        if (whoState == "stump") MainActivity.pendingRoute.value = Route.Dm(who.optString("node"), who.optString("nick"))
    }
    val ctx = LocalContext.current
    LaunchedEffect(msgs.size) {
        Engine.fire("mark_read", peer)
        NotificationManagerCompat.from(ctx).cancel(EngineService.notificationTag(peer))
    }
    val list = rememberLazyListState()
    LaunchedEffect(msgs.size) { if (msgs.isNotEmpty()) list.animateScrollToItem(msgs.lastIndex) }
    Column(Modifier.fillMaxSize()) {
        var confirmDelete by remember { mutableStateOf(false) }
        var confirmBlock by remember { mutableStateOf(false) }
        if (confirmBlock) ConfirmBlock(info.nameText().ifBlank { shortHash(peer) }, onDismiss = { confirmBlock = false }) {
            Engine.fire("block", peer)
            NotificationManagerCompat.from(ctx).cancel(EngineService.notificationTag(peer))
            confirmBlock = false
            back()
        }
        if (confirmDelete) ConfirmDialog(stringResource(R.string.delete_conv_title),
            stringResource(R.string.delete_conv_text, info.nameText().ifBlank { shortHash(peer) }),
            stringResource(R.string.delete), onDismiss = { confirmDelete = false }, onConfirm = {
                Engine.fire("delete_conversation", peer)
                NotificationManagerCompat.from(ctx).cancel(EngineService.notificationTag(peer))
                confirmDelete = false
                back()
            })
        TopBar(info.nameText().ifBlank { shortHash(peer) },
            listOfNotNull(shortHash(peer), if (info.isNull("hops")) null else hopsLabel(info)).joinToString("  "), back) {
            OverflowMenu(listOf(stringResource(R.string.delete_conv_menu) to { confirmDelete = true },
                stringResource(R.string.block) to { confirmBlock = true }))
        }
        if (stumpKey.startsWith("mesh:")) Row(Modifier.fillMaxWidth().background(Amber.Sidebar)
            .padding(horizontal = 12.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(stringResource(R.string.chat_is_stump), style = MaterialTheme.typography.labelMedium, modifier = Modifier.weight(1f))
            Spacer(Modifier.width(8.dp))
            Button(stringResource(R.string.chat_open_stump)) { go(Route.Node(stumpKey)) }
        }
        LazyColumn(Modifier.weight(1f).fillMaxWidth(), state = list, contentPadding = PaddingValues(vertical = 8.dp)) {
            items(msgs, key = { it.optLong("id") }) { m -> MessageRow(m) }
        }
        val scope = rememberCoroutineScope()
        if (whoState == "asking" || whoState == "changed") Column(Modifier.fillMaxWidth().background(Amber.Sidebar)
            .navigationBarsPadding().padding(12.dp)) {
            val at = who.optString("stump").takeIf { it.isNotBlank() && it != "null" } ?: "Stump"
            Text(stringResource(if (whoState == "asking") R.string.chat_who_asking else R.string.chat_who_changed, at),
                style = MaterialTheme.typography.bodyMedium.copy(color = Amber.Muted))
            if (whoState == "changed") {
                Spacer(Modifier.height(8.dp))
                Button(stringResource(R.string.chat_open_stump)) { go(Route.Dm(who.optString("node"), who.optString("nick"))) }
            }
        } else Composer(stringResource(R.string.message_hint), counter = { PacketCounter(it) },
            onVoice = { rec ->
                scope.launch(Dispatchers.Default) {
                    // The engine picks the codec for this person (Automatic: Opus off LoRa).
                    val mode = Engine.call("voice_mode_for", peer).toIntOrNull() ?: Codec2.MODE_1200
                    val bits = VoiceEncoder.encode(rec, mode) ?: return@launch
                    Engine.call("send_voice", peer, mode, bits)
                }
            }) { Engine.fire("send", peer, it) }
    }
}

@Composable
private fun MessageRow(m: JSONObject) {
    val mine = m.optInt("outgoing") == 1
    Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
        horizontalAlignment = if (mine) Alignment.End else Alignment.Start) {
        if (!m.isNull("audio_mode")) {
            VoiceBubble(m, mine)
            if (m.optString("content").isNotBlank()) Text(m.optString("content"), style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.padding(top = 4.dp))
        } else Box(Modifier.widthIn(max = 320.dp).clip(Large).background(if (mine) Amber.Panel else Amber.Sidebar)
            .border(1.dp, if (mine) Amber.Ember.copy(alpha = 0.45f) else Amber.Border, Large).padding(10.dp)) {
            SelectionContainer { Text(m.optString("content"), style = MaterialTheme.typography.bodyLarge) }
        }
        val meta = buildList {
            add(clock(m.optDouble("ts")))
            if (mine) add(stateGlyph(m.optString("state")))
            if (!mine && !m.isNull("rssi")) add("%.0f dBm".format(m.optDouble("rssi")))
            if (!mine && !m.isNull("snr")) add("%.1f dB".format(m.optDouble("snr")))
            if (!mine && m.optString("method") == "propagated") add(stringResource(R.string.via_node))
            if (m.optInt("verified", 1) == 0) add(stringResource(R.string.unverified))
            m.optString("attachments").takeIf { it.isNotBlank() && it != "null" }?.let { files ->
                add("[" + files.split(", ").map { said(it) }.joinToString(", ") + "]")
            }
        }.joinToString("  ")
        Text(meta, style = MaterialTheme.typography.labelSmall.copy(
            color = if (m.optString("state") == "failed") Amber.Error else Amber.Dim), modifier = Modifier.padding(top = 2.dp))
        if (mine && m.optString("state") == "failed") m.optString("reason").takeIf { it.isNotBlank() && it != "null" }?.let {
            Text(said(it), style = MaterialTheme.typography.bodySmall.copy(color = Amber.Error))
        }
    }
}


/** Long-press on a person: delete (they can come back) or block (they can't, until unblocked). */
@Composable
fun PersonActions(name: String, onDismiss: () -> Unit, onDelete: () -> Unit, onBlock: () -> Unit,
                  deleteText: String? = null, blockText: String? = null, address: String? = null) {
    androidx.compose.material3.AlertDialog(
        onDismissRequest = onDismiss, containerColor = Amber.Panel, shape = Large,
        title = { Text(name, style = MaterialTheme.typography.titleMedium) },
        text = {
            Column {
                if (address != null) ReachInfo(address)       // a Reticulum address: how it's reached now
                Column(Modifier.fillMaxWidth().clip(Small).clickable(onClick = onDelete).padding(vertical = 8.dp)) {
                    Text(stringResource(R.string.delete), style = MaterialTheme.typography.labelLarge.copy(color = Amber.Error))
                    Text(deleteText ?: stringResource(R.string.delete_person_text), style = MaterialTheme.typography.bodySmall)
                }
                Column(Modifier.fillMaxWidth().clip(Small).clickable(onClick = onBlock).padding(vertical = 8.dp)) {
                    Text(stringResource(R.string.block), style = MaterialTheme.typography.labelLarge.copy(color = Amber.Error))
                    Text(blockText ?: stringResource(R.string.block_person_text), style = MaterialTheme.typography.bodySmall)
                }
            }
        },
        confirmButton = {},
        dismissButton = {
            Text(stringResource(R.string.cancel), modifier = Modifier.clip(Small).clickable { onDismiss() }.padding(10.dp),
                style = MaterialTheme.typography.labelLarge.copy(color = Amber.Muted))
        })
}

@Composable
fun ConfirmBlock(name: String, onDismiss: () -> Unit, onConfirm: () -> Unit) =
    ConfirmDialog(stringResource(R.string.block_title, name), stringResource(R.string.block_text),
        stringResource(R.string.block), onConfirm = onConfirm, onDismiss = onDismiss)

package io.github.ruderigo.firefly.ui

import kotlinx.coroutines.delay
import android.content.ClipData
import android.content.ClipboardManager
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import io.github.ruderigo.firefly.R
import io.github.ruderigo.firefly.engine.nameText
import io.github.ruderigo.firefly.engine.Engine
import io.github.ruderigo.firefly.engine.objects
import io.github.ruderigo.firefly.radio.BlePairing
import io.github.ruderigo.firefly.radio.RadioLinks
import io.github.ruderigo.firefly.net.WifiHttp
import androidx.compose.runtime.saveable.rememberSaveable
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

@Composable
fun NetworkScreen(status: JSONObject, go: (Route) -> Unit) {
    val scope = rememberCoroutineScope()
    var settingsReload by remember { mutableStateOf(0) }
    val settings = engineData(JSONObject(), settingsReload) { Engine.obj("settings_get") }
    val radioSettings = settings.optJSONObject("radio") ?: JSONObject()
    val r = status.optJSONObject("radio") ?: JSONObject()
    val state = r.optString("state", "off")
    val paired = radioSettings.optJSONArray("ble_devices")?.objects() ?: emptyList()
    // Instant settings (LoRa on/off, keep-awake, Stump route) applied here too (Dec 13), the
    // same engine call Settings used; reload once it has taken.
    fun saveSettings(patch: JSONObject) {
        scope.launch { withContext(Dispatchers.IO) { Engine.callOk("settings_set", patch.toString()) }; settingsReload++ }
    }
    // Busy: a Search now or a Use being carried out, or an RNode being connected. The buttons
    // wait meanwhile. A press counts as busy at once, until the engine's status says so itself.
    var pressedAt by remember { mutableStateOf(0L) }
    var pressed by remember { mutableStateOf<String?>(null) }        // "search", or the address used
    var recheck by remember { mutableStateOf(0) }
    LaunchedEffect(pressedAt) { if (pressedAt > 0) { delay(2600); recheck++ } }      // look again once the grace is over
    val trying = r.optBoolean("busy") || state == "connecting" ||
        (recheck >= 0 && System.currentTimeMillis() - pressedAt < 2500)
    LaunchedEffect(trying) { if (!trying) pressed = null }
    var usbWaiting by remember { mutableStateOf(emptyList<String>()) }
    LaunchedEffect(status) {
        usbWaiting = try { Engine.links.usbNeedingPermission().map { RadioLinks.label(it) } } catch (_: Exception) { emptyList() }
    }

    LazyColumn(Modifier.fillMaxSize()) {
        item { ScreenTitle(stringResource(R.string.tab_network), stringResource(R.string.radio_tab_sub)) }

        // ---- Connection & Hardware: the radio on/off, the attached RNode, the hardware read-out.
        item {
            Section(stringResource(R.string.sec_connection), collapsible = true, startExpanded = false) {
                Toggle(stringResource(R.string.radio_enabled), radioSettings.optBoolean("enabled")) {
                    saveSettings(JSONObject().put("radio", JSONObject().put("enabled", it)))
                }
                Toggle(stringResource(R.string.keep_awake), radioSettings.optBoolean("keep_awake", true)) {
                    saveSettings(JSONObject().put("radio", JSONObject().put("keep_awake", it)))
                }
                Spacer(Modifier.height(10.dp))
                val stateText = when (state) {
                    "online" -> stringResource(R.string.radio_state_online)
                    "connecting" -> stringResource(R.string.radio_state_connecting)
                    "searching" -> stringResource(R.string.radio_state_searching)
                    "refused" -> stringResource(R.string.radio_state_refused)
                    "no devices" -> stringResource(R.string.radio_state_none)
                    else -> stringResource(R.string.radio_state_off)
                }
                Text(stateText, style = MaterialTheme.typography.titleMedium.copy(
                    color = when (state) { "online" -> Amber.Ember; "refused" -> Amber.Error; else -> Amber.Text }))
                r.optString("detail").takeIf { it.isNotBlank() }?.let {
                    Text(said(it), style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 2.dp))
                }
                Row(Modifier.padding(top = 10.dp)) {
                    Button(stringResource(if (trying && pressed == "search") R.string.searching_now else R.string.search_now),
                        enabled = !trying) {
                        pressed = "search"; pressedAt = System.currentTimeMillis()
                        Engine.searchRadio()
                    }
                    Spacer(Modifier.width(8.dp))
                    Button(stringResource(R.string.pair_ble), primary = false) { go(Route.Pair) }
                }
                if (usbWaiting.isNotEmpty()) {
                    Spacer(Modifier.height(10.dp))
                    Text(stringResource(R.string.usb_permission), style = MaterialTheme.typography.labelMedium)
                    usbWaiting.forEach { Text(it, style = MaterialTheme.typography.bodyMedium) }
                    Spacer(Modifier.height(6.dp))
                    Button(stringResource(R.string.allow_usb)) {
                        Engine.links.usbNeedingPermission().forEach { Engine.links.requestUsbPermission(it) }
                    }
                }
                if (paired.isNotEmpty()) {
                    Spacer(Modifier.height(14.dp))
                    Text(stringResource(R.string.paired_rnodes), style = MaterialTheme.typography.titleSmall,
                        modifier = Modifier.padding(bottom = 4.dp))
                    paired.forEach { d ->
                        Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text(d.nameText(), style = MaterialTheme.typography.bodyLarge)
                                Text(d.optString("address"), style = MaterialTheme.typography.labelSmall)
                            }
                            val inUse = state == "online" && r.optString("port").equals("ble:" + d.optString("address"), ignoreCase = true)
                            if (inUse) {
                                Text(stringResource(R.string.in_use), style = MaterialTheme.typography.labelMedium.copy(color = Amber.Ember))
                            } else {
                                val addr = d.optString("address")
                                val connectingThis = trying && (pressed.equals(addr, ignoreCase = true) ||
                                    (state == "connecting" && r.optString("port").equals("ble:$addr", ignoreCase = true)))
                                Button(stringResource(if (connectingThis) R.string.connecting_rnode else R.string.use_rnode),
                                    enabled = !trying) {
                                    pressed = addr; pressedAt = System.currentTimeMillis()
                                    Engine.fire("use_ble_device", addr)
                                }
                            }
                            Spacer(Modifier.width(8.dp))
                            Button(stringResource(R.string.forget), primary = false) { Engine.fire("remove_ble_device", d.optString("address")) }
                        }
                    }
                }
                // The RNode's full read-out, folded behind a chevron (Dec 13): kept for debugging
                // the LoRa link without crowding the section.
                if (state == "online") {
                    var showDetails by rememberSaveable { mutableStateOf(false) }
                    Row(Modifier.fillMaxWidth().clip(Small).clickable { showDetails = !showDetails }
                        .padding(top = 14.dp, bottom = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(stringResource(R.string.radio_details), style = MaterialTheme.typography.labelLarge, modifier = Modifier.weight(1f))
                        Text(if (showDetails) "⌃" else "⌄", style = MaterialTheme.typography.titleMedium.copy(color = Amber.Muted),
                            modifier = Modifier.padding(start = 6.dp, end = 4.dp))
                    }
                    if (showDetails) {
                        r.optString("device").takeIf { it.isNotBlank() && it != "null" }?.let { KeyValue(stringResource(R.string.rnode), it) }
                        KeyValue(stringResource(R.string.link), when (r.optString("kind")) {
                            "ble" -> "Bluetooth LE"; "usb" -> "USB"; else -> "Wi-Fi" })
                        KeyValue(stringResource(R.string.board), r.optString("board"))
                        KeyValue(stringResource(R.string.channel), "%.3f MHz  %d kHz  SF%d  4/%d  %d dBm".format(
                            r.optDouble("frequency", 0.0) / 1e6, r.optInt("bandwidth") / 1000, r.optInt("sf"), r.optInt("cr"), r.optInt("txpower")) +
                            if (r.optBoolean("confirmed")) "  ✓" else "  " + stringResource(R.string.not_confirmed))
                        if (!r.isNull("rssi")) KeyValue(stringResource(R.string.last_packet), "%d dBm  SNR %.1f dB".format(r.optInt("rssi"), r.optDouble("snr")))
                        if (!r.isNull("noise_floor")) KeyValue(stringResource(R.string.noise_floor), "${r.optInt("noise_floor")} dBm")
                        KeyValue(stringResource(R.string.channel_load), "%.1f %%  airtime %.1f %%".format(r.optDouble("channel_load", 0.0), r.optDouble("airtime", 0.0)))
                        if (!r.isNull("battery")) KeyValue(stringResource(R.string.battery), "${r.optInt("battery")} %" + if (r.optBoolean("charging")) " ⚡" else "")
                        KeyValue(stringResource(R.string.traffic), "↑ %s  ↓ %s".format(bytes(r.optLong("tx")), bytes(r.optLong("rx"))))
                    }
                }
            }
        }

        // ---- Radio Channel
        item { Section(stringResource(R.string.radio_channel), collapsible = true, startExpanded = false) { RadioChannelEditor() } }

        // ---- Transport & Propagation: where Stump messages ride, and the propagation node.
        item {
            val p = status.optJSONObject("propagation") ?: JSONObject()
            val on = p.optString("mode", "auto") != "off"
            Section(stringResource(R.string.sec_transport), collapsible = true, startExpanded = false) {
                Text(stringResource(R.string.stump_route), style = MaterialTheme.typography.labelMedium)
                Row(Modifier.padding(top = 4.dp)) {
                    listOf("auto" to R.string.stump_route_auto, "wifi" to R.string.stump_route_wifi,
                        "lora" to R.string.stump_route_lora).forEach { (v, label) ->
                        Chip(stringResource(label), settings.optString("stump_prefer", "wifi") == v) {
                            saveSettings(JSONObject().put("stump_prefer", v))
                        }
                    }
                }
                Text(stringResource(R.string.stump_route_help), style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.padding(top = 6.dp, bottom = 12.dp))
                Box(Modifier.fillMaxWidth().height(1.dp).background(Amber.Border))
                Spacer(Modifier.height(12.dp))
                Toggle(stringResource(R.string.prop_switch), on) { Engine.fire("propagation_set", it) }
                Text(stringResource(R.string.prop_switch_help), style = MaterialTheme.typography.bodySmall)
                androidx.compose.animation.AnimatedVisibility(on) {
                    Column(Modifier.padding(top = 8.dp)) { PropagationSummary(p, go) }
                }
            }
        }

        // ---- Live Airwaves (heard on LoRa) + the local network
        item { LiveAirwavesSection(status, go) }
        item { Spacer(Modifier.height(24.dp)) }
    }
}

/**
 * Live Airwaves (Dec 13): the Stumps and peers heard on LoRa (bars, hops, SNR, RSSI — the old
 * "Heard on LoRa", relocated and renamed, behaviour unchanged), then the local network's
 * interfaces and a Search network sweep for Stumps on the Wi-Fi.
 */
@Composable
private fun LiveAirwavesSection(status: JSONObject, go: (Route) -> Unit) {
    val scope = rememberCoroutineScope()
    val gateway by WifiHttp.gateway.collectAsState()
    val local by WifiHttp.local.collectAsState()
    var lan by remember { mutableStateOf<List<JSONObject>?>(null) }
    var sweeping by remember { mutableStateOf(false) }
    fun openStump(base: String) {
        scope.launch { val key = withContext(Dispatchers.IO) { Engine.call("stump_connect_wifi", base) }; if (key.isNotEmpty()) go(Route.Node(key)) }
    }
    fun searchLan() {
        val l = local ?: return
        if (sweeping) return
        sweeping = true
        scope.launch {
            val skip = JSONArray().apply { gateway?.let { put(it) } }.toString()
            lan = withContext(Dispatchers.IO) { Engine.arr("discover_lan", l.substringBefore('/'), l.substringAfter('/').toIntOrNull() ?: 24, skip).objects() }
            sweeping = false
        }
    }
    val mesh = engineData(emptyList<JSONObject>()) {
        Engine.arr("stump_nodes").objects().filter { "mesh" in (it.optJSONArray("transports")?.let { a -> List(a.length()) { i -> a.getString(i) } } ?: emptyList()) }
    }
    Section(stringResource(R.string.sec_live_airwaves), collapsible = true, startExpanded = false) {
        if (mesh.isEmpty()) Text(stringResource(R.string.find_lora_none), style = MaterialTheme.typography.bodySmall)
        else {
            Text(stringResource(R.string.find_lora_help), style = MaterialTheme.typography.bodySmall)
            for (n in mesh) LoraRow(n) { go(Route.Node(meshKey(n))) }
        }
        Spacer(Modifier.height(12.dp))
        Box(Modifier.fillMaxWidth().height(1.dp).background(Amber.Border))
        Spacer(Modifier.height(10.dp))
        // Notes about problems, then one row per interface (up/down, bytes as rnstatus writes them).
        val notes = listOfNotNull(status.optString("note").takeIf { it.isNotBlank() && it != "null" }) +
            (status.optJSONArray("interface_notes")?.let { a -> (0 until a.length()).map { a.optString(it) } } ?: emptyList())
        notes.forEach { n -> Text(n, modifier = Modifier.padding(vertical = 2.dp),
            style = MaterialTheme.typography.bodySmall.copy(color = Amber.Error)) }
        (status.optJSONArray("interfaces")?.objects() ?: emptyList()).forEach { i ->
            Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(8.dp).clip(Small).background(if (i.optBoolean("online")) Amber.Ember else Amber.Dim))
                Spacer(Modifier.width(10.dp))
                Column(Modifier.weight(1f)) {
                    Text(interfaceLabel(i), style = MaterialTheme.typography.labelLarge.copy(fontWeight = null))
                    val rns = i.optString("rns").takeIf { it.isNotBlank() && it != "null" }
                    val facts = listOfNotNull(rns, i.optString("mode").takeIf { it.isNotBlank() }?.let { "Mode: $it" },
                        if (i.has("peers")) "Peers: ${i.optInt("peers")} reachable" else null)
                    if (facts.isNotEmpty()) Text(facts.joinToString("  ·  "),
                        style = MaterialTheme.typography.labelSmall.copy(color = Amber.Dim))
                }
                Text("↑%s  ↓%s".format(i.optString("tx_text").ifBlank { bytes(i.optLong("tx")) },
                    i.optString("rx_text").ifBlank { bytes(i.optLong("rx")) }), style = MaterialTheme.typography.labelSmall)
            }
        }
        Button(stringResource(if (sweeping) R.string.find_lan_searching else R.string.local_search),
            primary = false, enabled = !sweeping && local != null, modifier = Modifier.padding(top = 8.dp)) { searchLan() }
        if (lan?.isEmpty() == true) Note(stringResource(R.string.find_lan_none))
        for (s in lan ?: emptyList()) Box(Modifier.padding(vertical = 4.dp)) {
            StumpFound(s, onOpen = { openStump(s.optString("base")) })
        }
    }
}

/** Line 1 of an interface: what it is in plain words, by Reticulum's type. */
@Composable
private fun interfaceLabel(i: JSONObject): String {
    val t = i.optString("type")
    return when {
        "AutoInterface" in t -> stringResource(R.string.if_local)
        "RNode" in t -> stringResource(R.string.if_lora)
        "TCP" in t -> stringResource(R.string.if_tcp)
        "LocalInterface" in t || "Shared" in i.optString("rns") -> stringResource(R.string.if_shared)
        else -> i.nameText()
    }
}

fun bytes(n: Long) = when {
    n < 1024 -> "$n B"; n < 1024 * 1024 -> "%.1f KB".format(n / 1024.0)
    n < 1024L * 1024 * 1024 -> "%.1f MB".format(n / 1048576.0); else -> "%.2f GB".format(n / 1073741824.0)
}

/** Find an RNode advertising over Bluetooth LE and pair with it. */
@Composable
fun PairScreen(back: () -> Unit) {
    val ctx = LocalContext.current
    val pairing = remember { BlePairing(ctx) }
    val found by pairing.found.collectAsState()
    val state by pairing.state.collectAsState()
    DisposableEffect(Unit) {
        if (pairing.available()) pairing.startScan()
        onDispose { pairing.stopScan() }
    }
    Column(Modifier.fillMaxSize()) {
        TopBar(stringResource(R.string.pair_ble), null, back) {
            if (state != "scanning" && pairing.available()) Button(stringResource(R.string.scan), primary = false) { pairing.startScan() }
        }
        LazyColumn(Modifier.weight(1f)) {
            item {
                Section(stringResource(R.string.before_pairing)) {
                    Text(stringResource(R.string.pairing_help), style = MaterialTheme.typography.bodyMedium)
                }
            }
            if (!pairing.available()) item { Empty(stringResource(R.string.bt_unavailable)) }
            item {
                val msg = when {
                    state == "scanning" -> stringResource(R.string.scanning)
                    state.startsWith("pairing:") -> stringResource(R.string.pairing_now)
                    state.startsWith("paired:") -> stringResource(R.string.paired_ok)
                    state.startsWith("failed:") -> state.removePrefix("failed:")
                    else -> ""
                }
                if (msg.isNotEmpty()) Text(msg, modifier = Modifier.padding(12.dp), style = MaterialTheme.typography.bodyMedium.copy(
                    color = if (state.startsWith("failed")) Amber.Error else if (state.startsWith("paired")) Amber.Ember else Amber.Muted))
            }
            items(found, key = { it.address }) { d ->
                Row(Modifier.fillMaxWidth().rowClick {
                    pairing.pair(d.address) { addr, name -> Engine.fire("add_ble_device", addr, name) }
                }, verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(d.name, style = MaterialTheme.typography.titleMedium)
                        Text("${d.address}  ${d.rssi} dBm", style = MaterialTheme.typography.labelSmall)
                    }
                    Text(if (d.bonded) stringResource(R.string.use_it) else stringResource(R.string.pair),
                        modifier = Modifier.clip(Medium).border(1.dp, Amber.Ember, Medium).padding(horizontal = 10.dp, vertical = 6.dp),
                        style = MaterialTheme.typography.labelLarge.copy(color = Amber.Ember))
                }
            }
        }
    }
}


/** The propagation node in use: who, how it was chosen, its limits, the last sync. */
@Composable
private fun PropagationSummary(p: JSONObject, go: (Route) -> Unit) {
    val node = p.optString("node").takeIf { it.isNotBlank() && it != "null" }
    val name = p.nameText().takeIf { it.isNotBlank() && it != "null" }
    val stump = p.optString("stump").takeIf { it.isNotBlank() && it != "null" }
    KeyValue(stringResource(R.string.node), when {
        node == null -> stringResource(if (p.optString("mode") == "off") R.string.prop_mode_off else R.string.none_heard)
        else -> (name ?: shortHash(node)) + if (stump != null) "  · " + stringResource(R.string.find_tag_yes) else ""
    })
    KeyValue(stringResource(R.string.prop_choice), stringResource(when (p.optString("mode")) {
        "manual" -> R.string.prop_mode_manual; "off" -> R.string.prop_mode_off; else -> R.string.prop_mode_auto }))
    if (node != null) {
        if (!p.isNull("transfer_limit_kb")) KeyValue(stringResource(R.string.prop_limit), "${p.optInt("transfer_limit_kb")} KB")
        val last = p.optDouble("last_sync", 0.0)
        KeyValue(stringResource(R.string.sync), said(p.optString("state")) +
            (if (last > 0) "  · " + clock(last) else "") +
            (if (!p.isNull("last_result") && p.optInt("last_result") > 0)
                "  · " + stringResource(R.string.prop_received, p.optInt("last_result")) else ""))
    }
    Text(stringResource(R.string.prop_help), style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 6.dp))
    Row(Modifier.padding(top = 10.dp)) {
        Button(stringResource(R.string.sync_now), enabled = node != null) { Engine.fire("sync") }
        Spacer(Modifier.width(8.dp))
        Button(stringResource(R.string.prop_choose), primary = false) { go(Route.Propagation) }
    }
}

/**
 * Choose where messages for offline people are left, and where FireFly
 * collects its own: automatic (a Stump's node first, since Stump nodes don't
 * peer yet and everyone around one should use the same), a heard node, an
 * address pasted from a node's /admin, or off.
 */
@Composable
fun PropagationScreen(back: () -> Unit) {
    val nodes = engineData(emptyList<JSONObject>()) { Engine.arr("propagation_nodes").objects() }
    val status by Engine.status.collectAsState()
    LaunchedEffect(Unit) { while (true) { Engine.refreshStatus(); kotlinx.coroutines.delay(2000) } }
    val mode = status.optJSONObject("propagation")?.optString("mode") ?: "auto"
    var addr by remember { mutableStateOf("") }
    var error by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxSize()) {
        TopBar(stringResource(R.string.prop_screen_title), null, back)
        LazyColumn(Modifier.weight(1f)) {
            item {
                Text(stringResource(R.string.prop_screen_help), style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.padding(12.dp))
            }
            item { ChoiceRow(stringResource(R.string.prop_mode_auto), stringResource(R.string.prop_auto_help), mode == "auto") {
                Engine.fire("use_propagation_node", "auto") } }
            item { Text(stringResource(R.string.prop_heard), style = MaterialTheme.typography.titleSmall, modifier = Modifier.padding(12.dp)) }
            if (nodes.isEmpty()) item { Empty(stringResource(R.string.prop_none_yet)) }
            items(nodes, key = { it.optString("hash") }) { n ->
                val enabled = n.isNull("enabled") || n.optBoolean("enabled")
                val details = buildList {
                    add(shortHash(n.optString("hash")))
                    if (!n.isNull("hops")) add(hopsLabel(n))
                    if (!n.isNull("transfer_limit_kb")) add("${n.optInt("transfer_limit_kb")} KB")
                    if (!n.isNull("stamp_cost")) add(stringResource(R.string.prop_cost, n.optInt("stamp_cost")))
                    if (n.optBoolean("waiting")) add(stringResource(R.string.prop_waiting))
                    else if (!enabled) add(stringResource(R.string.prop_switched_off))
                }.joinToString("  ")
                val title = (n.nameText().takeIf { it.isNotBlank() && it != "null" } ?: stringResource(R.string.propagation)) +
                    if (!n.isNull("stump") && n.optString("stump").isNotBlank()) "  · " + stringResource(R.string.find_tag_yes) else ""
                ChoiceRow(title, details, mode == "manual" && n.optBoolean("selected"), selectedHint = n.optBoolean("selected")) {
                    Engine.fire("use_propagation_node", n.optString("hash"))
                }
            }
            item {
                Section(stringResource(R.string.prop_by_address)) {
                    Field(addr, { addr = it.trim(); error = false }, Modifier.fillMaxWidth(), hint = stringResource(R.string.prop_addr_hint), mono = true)
                    if (error) Text(stringResource(R.string.prop_bad_addr), style = MaterialTheme.typography.bodySmall.copy(color = Amber.Error))
                    Button(stringResource(R.string.prop_use), modifier = Modifier.padding(top = 8.dp), enabled = addr.isNotBlank()) {
                        val clean = addr.lowercase().removePrefix("<").removeSuffix(">")
                        if (clean.length == 32 && clean.all { it in "0123456789abcdef" }) {
                            Engine.fire("use_propagation_node", clean); addr = ""
                        } else error = true
                    }
                }
            }
        }
    }
}

@Composable
private fun ChoiceRow(title: String, detail: String, chosen: Boolean, selectedHint: Boolean = false, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().rowClick(onClick), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(14.dp).clip(Small).border(1.dp, if (chosen) Amber.Ember else Amber.Border, Small)
            .background(if (chosen) Amber.Ember else Amber.Background))
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyLarge)
            if (detail.isNotBlank()) Text(detail, style = MaterialTheme.typography.labelSmall)
        }
        if (selectedHint && !chosen) Text(stringResource(R.string.prop_in_use), style = MaterialTheme.typography.labelSmall.copy(color = Amber.Ember))
    }
}

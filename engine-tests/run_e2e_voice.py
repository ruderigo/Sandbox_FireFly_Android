"""Sealed voice notes: over a Stump's Wi-Fi, and in numbered pieces over LoRa (Stump 1.0.0-beta.158).

    python3 run_e2e_voice.py

Over Wi-Fi: whole, or in pieces for someone the Stump reaches by radio. Over LoRa: straight to the
person, one packet at a time to a browser, whole to an app; coming in, the pieces make one note.
The Stump never gets the sound. The router is caught here: no radio.
"""
import json, os, random, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
sys.path.insert(0, HERE)
from types import SimpleNamespace
import RNS
from LXMF.LXMessage import LXMessage
from fake_stump import FakeRRC, rns_verify, serve_http
from firefly import api, e2e

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({str(detail)[:400]})" if detail and not ok else ""))
    fails += 0 if ok else 1
def wait(cond, secs=20):
    t = time.time()
    while time.time() - t < secs:
        if cond(): return True
        time.sleep(0.1)
    return False

C2 = open(os.path.join(HERE, "kristoff_1200.c2"), "rb").read()             # 5.0 s
OPUS = open(os.path.join(HERE, "kristoff_opus.ogg"), "rb").read()
K = "web:127.0.0.1"
events = []
class L:
    def onEvent(self, s): events.append(json.loads(s))
api.start(tempfile.mkdtemp(prefix="ff-e2e-voice-"), None, None, L())
c = api._core
api.settings_set(json.dumps({"display_name": "RodRod"}))
rrc = FakeRRC(rns_verify); rrc.hello_gate = True; rrc.enable_hello(); rrc.sealed_voice = True
serve_http(47731, rrc)
key = api.stump_connect_wifi("http://127.0.0.1:47731")
check("greeted and our key registered", wait(lambda: rrc.hello(K) == "done" and K in rrc.key_registered))
us, us_pub = c.address, c.identity.get_public_key().hex()

def person(nick):
    i = RNS.Identity(); pub = i.get_public_key().hex()
    rrc.users["web:" + nick] = {"nick": nick, "room": "main", "mesh": False}
    rrc.pubkeys[nick] = pub
    return i, pub, e2e.addr_for(pub)
def dm(i): return c.store.dm(i)
def notes(nick):
    return [m for m in json.loads(api.stump_dm_thread(key, nick)) if m["audio_mode"] is not None and not m["outgoing"]]
def deliver(nick, **d):
    with rrc.lock:
        rrc.inbox.setdefault(K, []).append({"id": rrc._id(), "ts": time.time(), "nick": nick, "kind": "dm", **d})
def heard_events(nick): return [e for e in events if e["type"] == "stump_dm" and e["nick"] == nick]

# ================================================================ Wi-Fi, out
bob, bob_pub, bob_addr = person("bob")
check("the codec chosen, when it goes whole", api.voice_mode_for_stump(key, "bob") == 16)
i = api.stump_send_voice(key, "bob", 16, OPUS)
check("a voice note on Wi-Fi: sent", wait(lambda: dm(i)["state"] == "sent"), dm(i))
whole = [g for g in rrc.voice_got if g[0] == "1"]
check("...sealed, in one", len(whole) == 1 and OPUS[200:260] not in whole[0][4], len(whole))
o = e2e.unseal(bob, e2e.as_line(whole[0][4]), from_pub_hex=us_pub)
check("...bob opens it, signed by us, the sound as it was", o["voice"] == (16, OPUS) and o["from_addr"] == us)
check("...with its length", whole[0][2] == dm(i)["audio_ms"], (whole[0][2], dm(i)["audio_ms"]))
mine = [g for g in rrc.voice_got if g[0] == "me"]
check("...and our own copy, sealed to us", len(mine) == 1 and e2e.unseal(c.identity, e2e.as_line(mine[0][4]), us_pub)["voice"] == (16, OPUS))
check("...marked as sealed", dm(i)["sealed"] == 1, dm(i))
time.sleep(4)
check("...our copy isn't shown as a note from someone", notes("RodRod") == [] and notes("bob") == [])

rrc.hold_next = True
i = api.stump_send_voice(key, "bob", 4, C2)
check("bob is away: sent, and kept for him", wait(lambda: dm(i)["state"] == "sent" and rrc.held.get(K)), dm(i))
time.sleep(4)
check("...still only sent", dm(i)["state"] == "sent", dm(i))
rrc.held[K].clear(); rrc.hold_next = False
check("...delivered once he read it", wait(lambda: dm(i)["state"] == "delivered"), dm(i))

eve, eve_pub, eve_addr = person("eve"); rrc.lora_people.add("eve"); rrc.voice_got.clear()
check("someone the Stump reaches by radio: Codec 2, not Opus", api.voice_mode_for_stump(key, "eve") == 4)
i = api.stump_send_voice(key, "eve", 4, C2 * 3)
check("...sent", wait(lambda: dm(i)["state"] == "sent"), dm(i))
p = [e2e.unseal(eve, m["body"], us_pub)["piece"] for m in rrc.inbox["web:eve"]]
check("...in pieces of one packet, nothing lost", [x["i"] for x in p] == list(range(9)) and b"".join(x["bits"] for x in p) == C2 * 3, [x["i"] for x in p])
i = api.stump_send_voice(key, "eve", 16, open(os.path.join(HERE, "kristoff_opus_8k.ogg"), "rb").read())
wait(lambda: dm(i)["state"] == "sent")
parts = [g for g in rrc.voice_got if g[0] == "p"][1:]
check("...a longer one takes several requests, numbered", len(parts) >= 2 and [g[3] for g in parts] == list(range(len(parts)))
      and all(len(g[4]) <= 8000 for g in parts), [(g[3], len(g[4])) for g in parts])

rrc.voice_how["bob"] = {"no": "no voice notes to LoRa on this Stump"}
i = api.stump_send_voice(key, "bob", 4, C2)
check("the Stump says no: not sent, in its words", wait(lambda: dm(i)["state"] == "failed") and "no voice notes to LoRa" in dm(i)["reason"], dm(i))
del rrc.voice_how["bob"]
person("toofast")
i = api.stump_send_voice(key, "toofast", 4, C2)
check("too fast: says so", wait(lambda: dm(i)["state"] == "failed") and "too fast" in dm(i)["reason"], dm(i))
j = api.stump_resend(key, "bob", i)
check("sent again by hand: it goes", j > 0 and wait(lambda: dm(j) and dm(j)["state"] == "sent"), j)

rrc.voice_got.clear(); person("carl"); wait(lambda: c.session(key).ensure_peer_key("carl")["state"] == "locked")
person("carl")                                      # the same name, another key
i = api.stump_send_voice(key, "carl", 4, C2)
check("a changed key: not sent, sealed or not", wait(lambda: dm(i)["state"] == "failed") and "changed" in dm(i)["reason"] and not rrc.voice_got, dm(i))

i = api.stump_send_voice(key, "alice", 4, C2)
check("no key: as it is, and marked so", wait(lambda: dm(i)["state"] == "sent") and dm(i)["sealed"] != 1 and not rrc.voice_got, dm(i))
rrc.sealed_voice = False; time.sleep(5.2)
i = api.stump_send_voice(key, "bob", 4, C2)
check("a Stump before beta.158: as it is, and marked so", wait(lambda: dm(i)["state"] == "sent") and dm(i)["sealed"] != 1, dm(i))
rrc.sealed_voice = True

# ================================================================ Wi-Fi, in
def note_from(who, addr, mode, bits, to=us_pub, ts=None):
    return e2e.seal_note(who, to, us, addr, "♪ 9.9 s", e2e.note_fields(mode, bits), ts or time.time())
raw = note_from(bob, bob_addr, 4, C2)
said = {"bytes": len(raw), "ms": 9900, "secs": 9.9, "sealed": True}
deliver("bob", body="♪ 9.9 s", voice=said, audio=raw)
check("a sealed note comes in: shown", wait(lambda: len(notes("bob")) == 1), notes("bob"))
n = notes("bob")[0]
check("...it plays: the sound bob sent", api.stump_dm_audio(n["id"]) == C2 and n["audio_mode"] == 4 and n["audio_playable"])
check("...its real length, not the one the Stump was told", n["audio_ms"] == 5000 and n["body"] == "♪ 5.0 s", n)
check("...marked as sealed", n["sealed"] == 1)
deliver("bob", body="♪ 9.9 s", voice=said, audio=raw); time.sleep(4)
check("...a repeat shows once", len(notes("bob")) == 1, notes("bob"))
mallory = RNS.Identity(); m_addr = e2e.addr_for(mallory.get_public_key().hex())
raw = note_from(mallory, m_addr, 4, C2); deliver("bob", body="♪ 5.0 s", voice={**said, "bytes": len(raw)}, audio=raw); time.sleep(4)
check("a note signed by someone else isn't bob's", len(notes("bob")) == 1, notes("bob"))

dave = RNS.Identity(); dave_pub = dave.get_public_key().hex(); dave_addr = e2e.addr_for(dave_pub)
raw = note_from(dave, dave_addr, 16, OPUS); deliver("dave", body="♪ 5.0 s", voice={**said, "bytes": len(raw)}, audio=raw)
check("from someone whose key we don't have: it says one came", wait(lambda: [m["state"] for m in json.loads(api.stump_dm_thread(key, "dave"))] == ["sealed"]))
rrc.pubkeys["dave"] = dave_pub; json.loads(api.stump_dm_e2e(key, "dave"))
check("...and it plays once we have it", len(notes("dave")) == 1 and api.stump_dm_audio(notes("dave")[0]["id"]) == OPUS, notes("dave"))

# ================================================================ LoRa, in
mesh = "mesh:" + rrc.node_lxmf
wait(lambda: (c.store.stump_node(key) or {}).get("lxmf") == rrc.node_lxmf)
c.store.upsert_stump_node(mesh, "mesh", rrc.node_lxmf, release="1.0.0-beta.160")
c.session(mesh)
def radio(who_addr, text, fields, ts, valid=True):
    c._on_message(SimpleNamespace(source_hash=bytes.fromhex(who_addr), hash=os.urandom(32), content=text.encode(), title=b"",
        title_as_string=lambda: "", fields=fields, signature_validated=valid, timestamp=ts, method=LXMessage.OPPORTUNISTIC))
before = len(notes("eve")); events.clear()
cut = e2e.cut_note(4, C2 * 3, 1234567)
order = [0, 2, 1, 4, 3, 5, 8, 6, 7]; at = time.time()
for k, x in enumerate(order[:4]): radio(eve_addr, *cut[x], at + x)
got = notes("eve")[before:]
check("pieces over LoRa: one note, from the first one", len(got) == 1 and got[0]["state"] == "receiving" and got[0]["reason"] == "4/9", got)
check("...it plays what's there, in order", api.stump_dm_audio(got[0]["id"]) == b"".join(cut[x][1][7][1] for x in (0, 1, 2, 4)) and got[0]["audio_playable"])
check("...no notification yet", heard_events("eve") == [], heard_events("eve"))
for x in order[3:]: radio(eve_addr, *cut[x], at + x)            # (piece 4 again: its receipt was lost)
got = notes("eve")[before:]
check("all there: the whole note, once", len(got) == 1 and got[0]["state"] == "received" and api.stump_dm_audio(got[0]["id"]) == C2 * 3, got)
check("...its length, and sealed", got[0]["audio_ms"] == 15000 and got[0]["body"] == "♪ 15.0 s" and got[0]["sealed"] == 1, got)
check("...one notification", wait(lambda: len(heard_events("eve")) == 1), heard_events("eve"))
radio(eve_addr, *cut[7], at + 7)
check("...a piece that comes again later changes nothing", len(notes("eve")[before:]) == 1 and api.stump_dm_audio(got[0]["id"]) == C2 * 3)
check("...none of it in Chats", not c.store.last_message_at(eve_addr))

cut = e2e.cut_note(16, OPUS, 42)
for x in range(len(cut) - 1): radio(eve_addr, *cut[x], at + 20 + x)
check("Opus in pieces: not playable until it's whole", notes("eve")[-1]["state"] == "receiving" and not notes("eve")[-1]["audio_playable"], notes("eve")[-1])
radio(eve_addr, *cut[-1], at + 40)
check("...then it is", notes("eve")[-1]["audio_playable"] and api.stump_dm_audio(notes("eve")[-1]["id"]) == OPUS)

cut = e2e.cut_note(4, C2, 77); count = len(notes("eve"))
radio(eve_addr, *cut[0], at + 50); radio(eve_addr, *cut[1], at + 51, valid=False); radio(eve_addr, *cut[2], at + 52)
check("a piece whose signature doesn't check out never joins", len(notes("eve")) == count + 1 and notes("eve")[-1]["reason"] == "2/3", notes("eve")[-1])

stranger = RNS.Identity(); s_addr = e2e.addr_for(stranger.get_public_key().hex())
cut = e2e.cut_note(4, C2, 5)
for x in range(3): radio(s_addr, *cut[x], at + 60 + x)
chat = c.store.messages(s_addr)
check("from someone we only know in Chats: one whole note there", len(chat) == 1 and c.store.message_audio(chat[0]["id"]) == (4, C2) and chat[0]["content"] == "", chat)
radio(eve_addr, "♪ 5.0 s", e2e.note_fields(4, C2), at + 70)
check("a whole note from an app: in the same conversation", api.stump_dm_audio(notes("eve")[-1]["id"]) == C2 and notes("eve")[-1]["body"] == "♪ 5.0 s", notes("eve")[-1])

# ================================================================ LoRa, out
api.settings_set(json.dumps({"stump_prefer": "lora"}))
c.can_reach = lambda a: True
c._wait_for_path = lambda h, wait=0: True
out, answer = [], [lambda k: True]
def outbound(m):
    m.pack(); out.append(m)
    fn = getattr(m, "_LXMessage__delivery_callback" if answer[0](len(out)) else "failed_callback", None)
    if fn: fn(m)
c.router.handle_outbound = outbound
c._introduced.update([bob_addr, eve_addr, rrc.node_lxmf])
c.know_person(rrc.node_lxmf, rrc.node_ident.get_public_key().hex())
def to(addr): return [m for m in out if m.destination_hash.hex() == addr]
def join(ms): return b"".join(x["bits"] for x in sorted((e2e.sound_of(m.fields)["piece"] for m in ms), key=lambda x: x["i"]))

c.store.set_key_kind(key, "bob", "page"); rrc.voice_got.clear()
check("to a browser over LoRa: Codec 2, whatever is chosen", api.voice_mode_for_stump(mesh, "bob") == 4)
i = api.stump_send_voice(mesh, "bob", 4, C2 * 3)
check("in pieces, delivered on the last receipt", wait(lambda: dm(i)["state"] == "delivered") and dm(i)["reason"] is None, dm(i))
check("...nine, of one packet each, the sound as it was", len(to(bob_addr)) == 9 and join(to(bob_addr)) == C2 * 3
      and all(m.method == LXMessage.OPPORTUNISTIC for m in to(bob_addr)), len(to(bob_addr)))
check("...nothing through the Stump", not to(rrc.node_lxmf) and not rrc.voice_got, (len(to(rrc.node_lxmf)), rrc.voice_got))
check("...marked as sealed", dm(i)["sealed"] == 1)

out.clear(); answer[0] = lambda k: k <= 4
i = api.stump_send_voice(mesh, "bob", 4, C2 * 3)
check("the receipts stop: it stops, and says how far it got", wait(lambda: dm(i)["state"] == "unconfirmed") and dm(i)["reason"] == "4/9" and len(to(bob_addr)) == 5, (dm(i), len(to(bob_addr))))
answer[0] = lambda k: True
check("again: the rest", api.stump_resend(mesh, "bob", i) == i and wait(lambda: dm(i)["state"] == "delivered"), dm(i))
pieces = [e2e.sound_of(m.fields)["piece"] for m in to(bob_addr)]
check("...of the same note, from where it stopped", [x["i"] for x in pieces] == [0, 1, 2, 3, 4, 4, 5, 6, 7, 8] and len({x["note"] for x in pieces}) == 1,
      [x["i"] for x in pieces])
check("...a note that arrived isn't sent again", api.stump_resend(mesh, "bob", i) == -1)

out.clear(); c.store.set_key_kind(key, "eve", "app")
check("to an app over LoRa: the codec chosen", api.voice_mode_for_stump(mesh, "eve") == 16)
i = api.stump_send_voice(mesh, "eve", 16, OPUS)
check("...whole, LXMF opens the link", wait(lambda: dm(i)["state"] == "delivered") and len(to(eve_addr)) == 1
      and e2e.sound_of(to(eve_addr)[0].fields)["voice"] == (16, OPUS), (dm(i), len(out)))

# ================================================================ each Stump's own rule for LoRa
from RNS.vendor import umsgpack
from firefly import stump
def may(k, nick): return json.loads(api.stump_voice_to(k, nick))
def beacon(rule, fresh=True, h=rrc.node_lxmf, name="Fake"):
    c._on_stump_beacon(h, name, "Beta A", [], boot="v1", release="1.0.0-beta.162", fresh=fresh, voice=rule)
data = lambda caps: umsgpack.packb(["stump", "Beta A", "Bois", bytes(16), [], caps])
check("the beacon says it: off, codec2, opus", [stump.voice_rule(stump.beacon_caps(data({"vl": v})).get("vl")) for v in ("off", "codec2", "opus", "loud", 3)]
      == ["off", "codec2", "opus", None, None])
check("...an older Stump's doesn't", stump.voice_rule(stump.beacon_caps(data({"r": "1.0.0-beta.161"})).get("vl")) is None)
check("a Stump that doesn't say: voice notes go", c.voice_rule(mesh) is None and may(mesh, "bob") == {"ok": True})
beacon("off"); out.clear()
check("a Stump that takes none over LoRa: known", may(mesh, "bob") == {"ok": False, "why": "stump"}, may(mesh, "bob"))
i = api.stump_send_voice(mesh, "bob", 4, C2)
check("...nothing leaves, and it says why", dm(i)["state"] == "failed" and "no voice notes over LoRa" in dm(i)["reason"] and not out, (dm(i), len(out)))
t = api.stump_send_dm(mesh, "bob", "text")
check("...texts still go", wait(lambda: dm(t)["state"] == "delivered"), dm(t))
other = "ab" * 16
beacon("codec2", h=other, name="Bois")
check("another Stump that takes them: its own answer", may("mesh:" + other, "bob") == {"ok": True} and not may(mesh, "bob")["ok"])
beacon("codec2", fresh=False)
check("an old copy of its beacon changes nothing", c.voice_rule(mesh) == "off", c.voice_rule(mesh))
beacon("codec2")
check("the admin turns them on: known from its next beacon", may(mesh, "bob") == {"ok": True})
j = api.stump_resend(mesh, "bob", i)
check("...and the note goes, sent again", j > 0 and wait(lambda: dm(j) and dm(j)["state"] == "delivered"), j)
api.settings_set(json.dumps({"stump_prefer": "wifi"}))
rrc.voice_lora = "off"
check("over Wi-Fi the poll says it too, for its LoRa side", wait(lambda: c.voice_rule(mesh) == "off"), c.voice_rule(mesh))
check("...over Wi-Fi, someone on the Wi-Fi can still get one", may(key, "bob") == {"ok": True}, may(key, "bob"))
check("...someone on LoRa can't, in the Stump's words", may(key, "eve") == {"ok": False, "why": "person",
      "said": "No voice notes to LoRa here (the admin's setting)."}, may(key, "eve"))
was = c.sessions[key].pipe.voice_plan; c.sessions[key].pipe.voice_plan = lambda n: {"no": "x", "unknown": True}
check("...a Stump that didn't answer isn't a no", may(key, "eve") == {"ok": True}); c.sessions[key].pipe.voice_plan = was

api.stump_dm_delete(key, "eve")
check("a deleted conversation keeps no sound of its unfinished notes",
      c.store._read("SELECT COUNT(*) AS n FROM voice_pieces WHERE bits IS NOT NULL AND peer=?", (eve_addr,))[0]["n"] == 0)

print("ALL E2E-VOICE TESTS PASSED" if fails == 0 else f"{fails} E2E-VOICE TEST(S) FAILED")
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

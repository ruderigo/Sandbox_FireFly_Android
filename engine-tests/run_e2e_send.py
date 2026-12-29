"""E2E over Wi-Fi: private messages leave FireFly sealed.

    python3 run_e2e_send.py

The Stump gets only sealed text, bob opens it and our signature checks out; our own copy comes
back and isn't shown as a message; no key: sent as is; a changed key: nothing goes, and what they
send waits, until the new key is taken.
"""
import json, os, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
sys.path.insert(0, HERE)
import RNS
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
        time.sleep(0.2)
    return False

K = "web:127.0.0.1"
class L:
    def onEvent(self, s): pass
api.start(tempfile.mkdtemp(prefix="ff-e2e-send-"), None, None, L())
c = api._core
api.settings_set(json.dumps({"display_name": "RodRod"}))

rrc = FakeRRC(rns_verify); rrc.hello_gate = True; rrc.enable_hello()
serve_http(47725, rrc)
key = api.stump_connect_wifi("http://127.0.0.1:47725")
check("greeted and our key registered", wait(lambda: rrc.hello(K) == "done" and K in rrc.key_registered))


def person(nick):
    i = RNS.Identity()
    rrc.users["web:" + nick] = {"nick": nick, "room": "main", "mesh": False}
    rrc.pubkeys[nick] = i.get_public_key().hex()
    return i, RNS.Destination.hash(i, "lxmf", "delivery").hex()
def got(nick):
    return [m["body"] for m in rrc.inbox.get("web:" + nick, [])]
def dm(i):
    return c.store._read("SELECT state, reason, body FROM stump_dms WHERE id=?", (i,))[0]
def shown(nick, outgoing=0):
    return [r["body"] for r in c.store._read("SELECT body FROM stump_dms WHERE nick=? AND outgoing=?", (nick, outgoing))]
def deliver(body, nick):
    with rrc.lock:
        rrc.inbox.setdefault(K, []).append({"id": rrc._id(), "ts": time.time(), "nick": nick, "body": body, "kind": "dm"})
app_pub = c.identity.get_public_key().hex()

bob, bob_addr = person("bob")
i = api.stump_send_dm(key, "bob", "salut bob, ça va?")
check("sent and confirmed", wait(lambda: dm(i)["state"] == "sent"), dm(i))
check("the Stump passed on sealed text only", len(got("bob")) == 1 and got("bob")[0].startswith("e2e1:"), got("bob"))
check("...and never saw the words", not any("salut bob" in l for _, l in rrc.sent_log), rrc.sent_log)
o = e2e.unseal(bob, got("bob")[0], from_pub_hex=app_pub)
check("bob opens it, signed by us", o["text"] == "salut bob, ça va?" and o["from_addr"] == c.address, o)
mine = [m for m in rrc.inbox.get(K, []) if m.get("to")]
check("our own copy is kept by the Stump, sealed to us",
      len(mine) == 1 and e2e.unseal(c.identity, mine[0]["body"], from_pub_hex=app_pub)["text"] == "salut bob, ça va?", mine)
time.sleep(5)
check("...and isn't shown as a message", shown("RodRod") == [] and shown("bob", 1) == ["salut bob, ça va?"],
      (shown("RodRod"), shown("bob", 1)))
check("the conversation says locked, and the Stump has our key",
      (lambda s: s["state"] == "locked" and s["mine"])(json.loads(api.stump_dm_e2e(key, "bob"))))

i = api.stump_send_dm(key, "alice", "hello alice")
check("no key: sent as is", wait(lambda: dm(i)["state"] == "sent")
      and any(l == "/msg alice hello alice" for _, l in rrc.sent_log), (dm(i), rrc.sent_log[-1:]))
check("...and the conversation says not secure", json.loads(api.stump_dm_e2e(key, "alice"))["state"] == "not_secure")

i = api.stump_send_dm(key, "bob", "é" * 1500)
check("too long once sealed: not sent, and says why", wait(lambda: dm(i)["state"] == "failed") and "too long" in dm(i)["reason"], dm(i))

old = len(got("bob"))
bob2, bob2_addr = person("bob")                         # the same name, another key
i = api.stump_send_dm(key, "bob", "secret")
check("a changed key: not sent, sealed or not", wait(lambda: dm(i)["state"] == "failed") and len(got("bob")) == old, dm(i))
st = json.loads(api.stump_dm_e2e(key, "bob"))
check("...the conversation says changed, with the new key", st["state"] == "changed" and st["new_pub"] == rrc.pubkeys["bob"], st)
deliver(e2e.seal(bob2, app_pub, c.address, bob2_addr, "it's me, new phone", time.time()), "bob")
time.sleep(5)
check("...their message isn't shown yet", "it's me, new phone" not in shown("bob"), shown("bob"))
api.stump_dm_trust(key, "bob", st["new_pub"])
check("once trusted, it's shown", wait(lambda: "it's me, new phone" in shown("bob")), shown("bob"))
time.sleep(4)
i = api.stump_send_dm(key, "bob", "welcome back")
check("...and ours goes, sealed to the new key", wait(lambda: dm(i)["state"] == "sent")
      and e2e.unseal(bob2, got("bob")[-1], from_pub_hex=app_pub)["text"] == "welcome back", dm(i))

# --- "sent", then "delivered" only when the Stump says it was read ---
rrc.boot = "aaaa0001"
time.sleep(4)
rrc.hold_next = True
i = api.stump_send_dm(key, "bob", "are you there?")
check("kept for bob: sent", wait(lambda: dm(i)["state"] == "sent"), dm(i))
time.sleep(5)
check("...still only sent while the Stump keeps it", dm(i)["state"] == "sent", dm(i))
rrc.held[K].clear()
check("...delivered once he read it", wait(lambda: dm(i)["state"] == "delivered"), dm(i))

i = api.stump_send_dm(key, "bob", "lost in a reboot")
wait(lambda: dm(i)["state"] == "sent")
time.sleep(3)
with rrc.lock:                                          # the Stump restarts: new run, numbers from 1, memory gone
    rrc.boot, rrc.next_id = "bbbb0002", 0
    rrc.held.clear(); rrc.inbox.clear()
    for r in rrc.rooms: rrc.rooms[r] = []
    rrc.key_registered.clear()
    rrc._post("main", "bob", "back after the reboot")
deliver(e2e.seal(bob2, app_pub, c.address, bob2_addr, "new number, low id", time.time()), "bob")
check("after a reboot, what comes under low numbers shows", wait(lambda: "new number, low id" in shown("bob")), shown("bob"))
check("...once", shown("bob").count("new number, low id") == 1)
time.sleep(4)
check("...and what the reboot lost never says delivered", dm(i)["state"] == "sent", dm(i))
rrc.hold_next = False

# --- someone on LoRa: a long text goes in pieces, each sealed ---
eve, _ = person("eve"); rrc.lora_people.add("eve")
long = " ".join(f"mot{n}" for n in range(90))
i = api.stump_send_dm(key, "eve", long)
check("long, to someone on LoRa: sent", wait(lambda: dm(i)["state"] == "sent"), dm(i))
parts = [e2e.unseal(eve, b, from_pub_hex=app_pub)["text"] for b in got("eve")]
check("...in pieces of one packet, nothing lost", len(parts) > 1 and " ".join(parts) == long
      and all(len(p.encode()) <= 287 for p in parts), parts)
person("refused")
i = api.stump_send_dm(key, "refused", "hi")
check("refused by the Stump: not sent, with its reason",
      wait(lambda: dm(i)["state"] == "failed") and "too long for LoRa" in dm(i)["reason"], dm(i))

print("ALL E2E-SEND TESTS PASSED" if fails == 0 else f"{fails} E2E-SEND TEST(S) FAILED")
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

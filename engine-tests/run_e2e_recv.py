"""E2E over Wi-Fi: receiving a sealed DM — open it, check the signer, show it once.

    python3 run_e2e_recv.py

A sealed DM (body "e2e1:…") in the poll is opened with our key and its signature checked against
the key we hold for that nick (fetched if we don't have it). A message signed by someone else, or
a repeat, is not shown.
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
api.start(tempfile.mkdtemp(prefix="ff-e2e-recv-"), None, None, L())
c = api._core
api.settings_set(json.dumps({"display_name": "RodRod"}))

rrc = FakeRRC(rns_verify); rrc.hello_gate = True; rrc.enable_hello()
serve_http(47721, rrc)
key = api.stump_connect_wifi("http://127.0.0.1:47721")
check("greeted and our key registered", wait(lambda: rrc.hello(K) == "done" and K in rrc.key_registered))

app_pub = c.identity.get_public_key().hex()
app_addr = c.address

bob = RNS.Identity(); bob_pub = bob.get_public_key().hex()
bob_addr = RNS.Destination.hash(bob, "lxmf", "delivery").hex()
rrc.pubkeys["bob"] = bob_pub

# opening the thread fetches and locks bob's key
st = json.loads(api.stump_dm_e2e(key, "bob"))
check("thread with bob is locked once opened", st.get("state") == "locked", st)

def dm_bodies():
    return [r["body"] for r in c.store._read(
        "SELECT body FROM stump_dms WHERE node=? AND nick=? AND outgoing=0", (key, "bob"))]

def deliver(body, nick="bob"):
    with rrc.lock:
        rrc.inbox.setdefault(K, []).append({"id": rrc._id(), "ts": time.time(), "nick": nick, "body": body, "kind": "dm"})

# a genuine sealed DM from bob -> shown as plain text
sealed = e2e.seal(bob, app_pub, app_addr, bob_addr, "salut appy, au parc?", time.time())
deliver(sealed)
check("a sealed DM from bob opens and is shown", wait(lambda: "salut appy, au parc?" in dm_bodies()), dm_bodies())
check("...the e2e1: blob itself is never stored", not any(b.startswith("e2e1:") for b in dm_bodies()))

# the very same sealed blob again -> shown once
deliver(sealed)
time.sleep(2)
check("a repeat of the same sealed DM is shown once",
      dm_bodies().count("salut appy, au parc?") == 1, dm_bodies())

# the app restarted: nothing remembered in memory, and the Stump hands everything back
sess = c.sessions[key]
sess._seen_sealed.clear(); sess.seen_remote.clear(); sess.pipe.since = 0
time.sleep(5)
check("...still once after the app restarts", dm_bodies().count("salut appy, au parc?") == 1, dm_bodies())

# sealed to us but signed by someone else, claimed to be from bob -> dropped
carol = RNS.Identity()
carol_addr = RNS.Destination.hash(carol, "lxmf", "delivery").hex()
spoof = e2e.seal(carol, app_pub, app_addr, carol_addr, "give me your location", time.time())
deliver(spoof, nick="bob")
time.sleep(2)
check("a DM signed by the wrong key is not shown", "give me your location" not in dm_bodies(), dm_bodies())
json.loads(api.stump_dm_e2e(key, "bob"))
check("...nor after bob's key is asked for again", "give me your location" not in dm_bodies(), dm_bodies())

rrc.users["web:zoe"] = {"nick": "zoe", "room": "bavard", "mesh": False, "away": True}
check("over Wi-Fi: someone in another room is listed, with the room and away",
      wait(lambda: ["zoe", "bavard", 1] in json.loads(api.stump_view(key))["who"]["people"]))

# --- over LoRa: the Stump hands us the browser's sealed text as an ordinary line ---
mesh = "mesh:" + rrc.node_lxmf
check("the Stump's Wi-Fi and LoRa sides are one", wait(lambda: (c.store.stump_node(key) or {}).get("lxmf") == rrc.node_lxmf))
ms = c.session(mesh)
def thread(nick):
    return c.store._read("SELECT body, state FROM stump_dms WHERE nick=? AND outgoing=0 ORDER BY id", (nick,))
def by_radio(ident, addr, nick, text):
    blob = e2e.seal(ident, app_pub, app_addr, addr, text, time.time())
    ms.on_mesh_content(f"[DM] <{nick}>: {blob}")
    return blob
blob = by_radio(bob, bob_addr, "bob", "par la radio")
check("over LoRa, it opens with the key we got over Wi-Fi", {"body": "par la radio", "state": "received"} in map(dict, thread("bob")), thread("bob"))
deliver(blob); time.sleep(3)
check("...and shows once if it comes over Wi-Fi too", [r["body"] for r in thread("bob")].count("par la radio") == 1, thread("bob"))

dave = RNS.Identity(); dave_addr = RNS.Destination.hash(dave, "lxmf", "delivery").hex()
blob = by_radio(dave, dave_addr, "dave", "coucou")
ms.on_mesh_content(f"[DM] <dave>: {blob}")
check("someone whose key we don't have: it says one came, once, and not the text",
      [r["state"] for r in thread("dave")] == ["sealed"] and "coucou" not in str([r["body"] for r in thread("dave")]), thread("dave"))
check("...the conversation shows it, without the sealed text",
      [m["state"] for m in json.loads(api.stump_dm_thread(key, "dave"))] == ["sealed"])
rrc.pubkeys["dave"] = dave.get_public_key().hex()
json.loads(api.stump_dm_e2e(key, "dave"))
check("...and it opens once we have their key", [dict(r) for r in thread("dave")] == [{"body": "coucou", "state": "received"}], thread("dave"))

print(("ALL E2E-RECV TESTS PASSED" if fails == 0 else f"{fails} E2E-RECV TEST(S) FAILED"))
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

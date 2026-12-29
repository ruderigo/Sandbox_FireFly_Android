"""Who someone is, asked over LoRa (/key, Stump 1.0.0-beta.159): sealed from the first message.

    python3 run_key_lora.py

Two people who only have LoRa: the phone never met bob on the Stump's Wi-Fi. It asks the Stump,
which sends bob's own announce and his address; the message waits, then goes straight to him.
Unsealed through the Stump only when it says he has no key, never because nothing answered. A new
key has to be taken by hand. The router is caught here: no radio.
"""
import json, os, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
import RNS
from firefly import api, e2e
from firefly.stump_session import StumpSession

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({str(detail)[:400]})" if detail and not ok else ""))
    fails += 0 if ok else 1
def wait(cond, secs=15):
    t = time.time()
    while time.time() - t < secs:
        if cond(): return True
        time.sleep(0.1)
    return False
class L:
    def onEvent(self, s): pass
api.start(tempfile.mkdtemp(prefix="ff-key-"), None, None, L())
c = api._core
api.settings_set(json.dumps({"display_name": "RodRod", "stump_prefer": "lora"}))
StumpSession.KEY_AGAIN_S = 0.3

LX = "ef" * 16; K = "mesh:" + LX
def release(beta): c.store.upsert_stump_node(K, "mesh", LX, name="LaBuche", last_seen=time.time(), release=f"1.0.0-beta.{beta}")
release(160)
s = c.session(K)
c.can_reach = lambda a: True
c._wait_for_path = lambda h, wait=0: True
c._recall = lambda h, wait=0: RNS.Identity.recall(h)        # (no path to ask for here)
asked, out, answer = [], [], [True]
s.pipe.send = lambda line, control=False: asked.append(line)
def outbound(m):
    out.append(m); m.pack()
    fn = getattr(m, "_LXMessage__delivery_callback" if answer[0] else "failed_callback", None)
    if fn: fn(m)
c.router.handle_outbound = outbound

def person(announce=True):
    i = RNS.Identity()
    addr = e2e.addr_for(i.get_public_key().hex())
    if announce: hear(i, addr)
    return i, addr
def hear(i, addr):
    RNS.Identity.remember(None, bytes.fromhex(addr), i.get_public_key(), None)
    c._introduced.add(addr)
def status(nick): return json.loads(api.stump_dm_e2e(K, nick))
def dm(i): return c.store._read("SELECT state, reason FROM stump_dms WHERE id=?", (i,))[0]
def to(addr): return [m.content_as_string() for m in out if m.destination_hash.hex() == addr]

# --- opening the conversation asks, once ---
bob, bob_addr = person()
check("opening the conversation: waiting for the key", status("bob")["state"] == "waiting", status("bob"))
wait(lambda: asked)
for _ in range(3): status("bob")
check("...asked once, however often the screen looks", asked == ["/key bob"], asked)
s.on_mesh_content("[KEY] bob ?")
check("being asked elsewhere: asks again", wait(lambda: asked == ["/key bob"] * 2), asked)
i1, i2 = api.stump_send_dm(K, "bob", "first"), api.stump_send_dm(K, "bob", "second")
time.sleep(0.5)
check("messages wait meanwhile", dm(i1)["state"] == dm(i2)["state"] == "pending" and not out, (dm(i1), len(out)))
s.on_mesh_content(f"[KEY] bob {bob_addr} page")
check("then go straight to him, and arrive", wait(lambda: dm(i1)["state"] == dm(i2)["state"] == "delivered"), (dm(i1), dm(i2)))
check("...both, sealed to his address", sorted(to(bob_addr)) == ["first", "second"], to(bob_addr))
check("...nothing through the Stump", not any(a.startswith("/msg") for a in asked), asked)
st = status("bob")
check("locked, with the code to compare", st["state"] == "locked" and st["code"] == e2e.safety_code(
    c.identity.get_public_key().hex(), bob.get_public_key().hex()), st)
check("...and remembered as in a browser", c.store.stump_key(K, "bob")["kind"] == "page")
check("nothing of it shows in the room", not any("[KEY]" in l["body"] for l in json.loads(api.stump_view(K))["lines"]))

# --- no key ---
asked.clear()
i = api.stump_send_dm(K, "old", "hello")
wait(lambda: asked); s.on_mesh_content("[KEY] old -")
check("no key for them: through the Stump", wait(lambda: "/msg old hello" in asked), asked)
check("...and the conversation says so", status("old") == {"state": "lora", "why": "no_key", "plain": False}, status("old"))
api.stump_send_dm(K, "old", "again")
check("...the next one doesn't ask again at once", wait(lambda: "/msg old again" in asked) and asked.count("/key old") == 1, asked)

# --- no answer ---
asked.clear(); StumpSession.KEY_WAIT_S = 0.5
i = api.stump_send_dm(K, "zoe", "are you there")
check("no answer from the Stump: not sent, and says so", wait(lambda: dm(i)["state"] == "failed") and "didn't say who" in dm(i)["reason"], dm(i))
check("...never unsealed instead", not any(a.startswith("/msg") for a in asked), asked)
check("...the conversation is still waiting", status("zoe")["state"] == "waiting" and status("zoe")["why"] == "no_answer", status("zoe"))
zoe, zoe_addr = person()
s.on_mesh_content(f"[KEY] zoe {zoe_addr} app")
check("an answer that comes late is still taken", wait(lambda: status("zoe")["state"] == "locked"), status("zoe"))
StumpSession.KEY_WAIT_S = 20

# --- what isn't an answer ---
asked.clear()
mallory, mallory_addr = person()
status("eve"); wait(lambda: asked)
s.on_mesh_content(f"[KEY] eve {mallory_addr} page", verified=False)
s.on_mesh_content(f"[DM] <mallory>: hi\n[KEY] eve {mallory_addr} page")
s.on_mesh_content(f"[KEY] eve {mallory_addr} page", title="#main")
s.on_mesh_content(f"[KEY] nobody {mallory_addr} page")
time.sleep(0.6)
check("not signed by the Stump, inside a message, in a room, or not asked for: nothing taken",
      status("eve")["state"] == "waiting" and c.store.stump_key(K, "eve") is None and c.store.stump_key(K, "nobody") is None, status("eve"))
s.on_mesh_content(f"[KEY] eve {mallory_addr} page\n→ #main")
s.on_mesh_content(f"→ #main\n[DM] <mallory>: hi\n[KEY] eve {mallory_addr} page")
time.sleep(0.4)
check("...nor among other lines", status("eve")["state"] == "waiting" and c.store.stump_key(K, "eve") is None, status("eve"))
eve, eve_addr = person()
s.on_mesh_content(f"→ #main\n[KEY] eve {eve_addr} page")
check("behind the room it put us back in (Stumps up to beta.161): taken", wait(lambda: status("eve")["state"] == "locked"), status("eve"))
check("...and the room is followed", s.room == "main", s.room)

# --- another key for someone we know ---
asked.clear(); answer[0] = False
bob2, bob2_addr = person()
i = api.stump_send_dm(K, "bob", "hey")
check("no receipt: no confirmation yet", wait(lambda: dm(i)["state"] == "unconfirmed"), dm(i))
time.sleep(0.3)
check("...the Stump said who he is just now: not asked again", not asked, asked)
s.key_asked["bob"]["at"] -= 700
i = api.stump_send_dm(K, "bob", "hey?")
check("...later, it's asked who he is now", wait(lambda: asked == ["/key bob"]), asked)
s.on_mesh_content(f"[KEY] bob {bob2_addr} page")
check("another key: the conversation says it changed", wait(lambda: status("bob")["state"] == "changed"), status("bob"))
check("...with the new one to compare", status("bob")["new_pub"] == bob2.get_public_key().hex())
answer[0] = True; n = len(out)
i = api.stump_send_dm(K, "bob", "secret")
check("...nothing goes to either", wait(lambda: dm(i)["state"] == "failed") and "changed" in dm(i)["reason"] and len(out) == n, dm(i))
api.stump_dm_trust(K, "bob", bob2.get_public_key().hex())
i = api.stump_send_dm(K, "bob", "hello again")
check("once taken, it goes to the new one", wait(lambda: dm(i)["state"] == "delivered") and "hello again" in to(bob2_addr), dm(i))
check("...locked again", status("bob")["state"] == "locked", status("bob"))

# --- someone whose key came over Wi-Fi ---
W = "wifi:http://10.0.0.9"
c.store.upsert_stump_node(W, "wifi", "http://10.0.0.9", lxmf=LX)
dan, dan_addr = person()
c.store.remember_stump_key(W, "dan", dan.get_public_key().hex(), dan_addr)
asked.clear()
check("known from the Wi-Fi: locked over LoRa, nothing asked", status("dan")["state"] == "locked" and not asked, (status("dan"), asked))

# --- a long text to a closed page: the Stump keeps it, so all of it has to be there ---
c.store.set_key_kind(W, "dan", "page"); answer[0] = False; n = len(out)
long = " ".join(f"mot{x}" for x in range(150))
i = api.stump_send_dm(K, "dan", long)
check("a long text with no receipt: no confirmation yet", wait(lambda: dm(i)["state"] == "unconfirmed" and len(out) - n >= 4), (dm(i), len(out) - n))
check("...every piece left, once", " ".join(m.content_as_string() for m in out[n:]) == long, len(out) - n)
answer[0] = True

# --- older Stumps, and the Stump itself ---
asked.clear(); release(158)
check("a Stump before beta.159 isn't asked", status("kim") == {"state": "lora", "plain": False} and not asked, (status("kim"), asked))
api.stump_send_dm(K, "kim", "yo")
check("...through it, as before", wait(lambda: asked == ["/msg kim yo"]), asked)
release(160); asked.clear()
check("the Stump itself isn't asked about", status("LaBuche")["state"] == "lora" and not asked, (status("LaBuche"), asked))

print("ALL KEY-LORA TESTS PASSED" if fails == 0 else f"{fails} KEY-LORA TEST(S) FAILED")
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

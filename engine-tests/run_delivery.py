"""Private messages when things get lost: each one arrives, once, in order (28 Dec, Team Stump's review).

    python3 run_delivery.py

Over Wi-Fi the Stump's answer is lost, over LoRa a packet or a receipt is, and the Stump restarts.
A message is never "not sent" when it may be at its reader, and one sent again keeps its id, so
its reader sees it once. The router is caught here: no radio.
"""
import json, os, sys, tempfile, threading, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
sys.path.insert(0, HERE)
import RNS
from fake_stump import FakeRRC, rns_verify, serve_http
from firefly import api, e2e, stump
from firefly.stump_session import Unsure, _Result, why_not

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
class L:
    def onEvent(self, s): pass
api.start(tempfile.mkdtemp(prefix="ff-delivery-"), None, None, L())
c = api._core
api.settings_set(json.dumps({"display_name": "RodRod"}))
K = "web:127.0.0.1"
rrc = FakeRRC(rns_verify); rrc.enable_hello(); rrc.sealed_voice = True      # /hello is there, not asked for
rrc.boot = "b1"
serve_http(47741, rrc)
key = api.stump_connect_wifi("http://127.0.0.1:47741")
s = c.session(key)
check("a Stump that doesn't ask who we are: we say it all the same", wait(lambda: rrc.users.get(K, {}).get("nick") == "RodRod"), rrc.users.get(K))
check("...with our key", wait(lambda: K in rrc.key_registered))

def person(nick):
    i = RNS.Identity(); pub = i.get_public_key().hex()
    rrc.users["web:" + nick] = {"nick": nick, "room": "main", "mesh": False}
    rrc.pubkeys[nick] = pub
    return i, pub, e2e.addr_for(pub)
def dm(i): return c.store.dm(i)
def got(who, nick):
    """What reached this person: (its id, the text, the sealed bytes)."""
    out = []
    for m in rrc.inbox.get("web:" + nick, []):
        o = e2e.unseal(who, m["body"], c.identity.get_public_key().hex())
        out.append((o["message_hash"], o["text"], m["body"]))
    return out

# ================================================================ Wi-Fi: the answer is lost
class Lossy:
    """The Stump gets the request; its answer doesn't always come back."""
    def __init__(self, http): self.http, self.lose, self.refuse, self.posts = http, 0, False, 0
    def __getattr__(self, n): return getattr(self.http, n)
    def request(self, method, url, headers, body, timeout_ms):
        if method != "POST" or "/rrc/send" not in url and "/rrc/voice" not in url:
            return self.http.request(method, url, headers, body, timeout_ms)
        self.posts += 1
        if self.refuse: return _Result(-1, b"Connection refused")
        r = self.http.request(method, url, headers, body, timeout_ms)
        if self.lose > 0:
            self.lose -= 1
            return _Result(-1, b"Read timed out")
        return r
net = s.pipe.http = Lossy(s.pipe.http)
s.relocate = lambda *a, **k: None               # (it's nowhere else)
s.pipe.NO_ANSWER_AGAIN_S = (0.2, 0.3)

bob, bob_pub, bob_addr = person("bob")
net.lose = 1
i = api.stump_send_dm(key, "bob", "one")
check("one answer lost: it's sent all the same", wait(lambda: dm(i)["state"] == "sent"), dm(i))
g = got(bob, "bob")
check("...posted again as the very same bytes, so bob's page shows it once", len(g) == 2 and len({x[2] for x in g}) == 1, len(g))

net.lose = 99; n = len(got(bob, "bob"))
i = api.stump_send_dm(key, "bob", "two")
check("no answer at all: no confirmation, not \"not sent\"", wait(lambda: dm(i)["state"] == "unconfirmed") and dm(i)["reason"] is None, dm(i))
check("...and it had arrived", {x[1] for x in got(bob, "bob")[n:]} == {"two"})
net.lose = 0; rows = len(json.loads(api.stump_dm_thread(key, "bob")))
check("sent again by hand: the same message, in its place", api.stump_resend(key, "bob", i) == i and wait(lambda: dm(i)["state"] == "sent"), dm(i))
check("...with the same id: once on bob's screen", len({x[0] for x in got(bob, "bob")[n:]}) == 1 and len(got(bob, "bob")) > n + 1)
check("...and once on ours", len(json.loads(api.stump_dm_thread(key, "bob"))) == rows)
check("...a message that arrived isn't sent again", api.stump_resend(key, "bob", i) == -1)

net.refuse = True; n = len(got(bob, "bob")); net.posts = 0
i = api.stump_send_dm(key, "bob", "three")
check("nothing listening there: not sent, for certain", wait(lambda: dm(i)["state"] == "failed") and "not sent" in dm(i)["reason"], dm(i))
check("...it isn't tried again and again", net.posts == 1, net.posts)
net.refuse = False
j = api.stump_resend(key, "bob", i)
check("...again by hand: it goes as a new one", j != i and dm(i) is None and wait(lambda: dm(j)["state"] == "sent") and [x[1] for x in got(bob, "bob")[n:]] == ["three"], j)

C2 = open(os.path.join(HERE, "kristoff_1200.c2"), "rb").read()
rrc.voice_got.clear(); net.lose = 1
i = api.stump_send_voice(key, "bob", 4, C2)
check("a voice note whose answer is lost: no confirmation", wait(lambda: dm(i)["state"] == "unconfirmed"), dm(i))
check("...not posted again by itself (one every 5 s)", len(rrc.voice_got) == 1, len(rrc.voice_got))
check("...again by hand: the same note", api.stump_resend(key, "bob", i) == i and wait(lambda: dm(i)["state"] == "sent"), dm(i))
v = [e2e.unseal(bob, e2e.as_line(x[4]), c.identity.get_public_key().hex()) for x in rrc.voice_got if x[0] == "1"]
check("...with the same id", len(v) == 2 and v[0]["message_hash"] == v[1]["message_hash"], len(v))

for t, sure in (("Connection refused", True), ("failed to connect to /192.168.4.1 (port 80) from /192.168.4.2 after 8000ms", True),
                ("Unable to resolve host \"x\"", True), ("EHOSTUNREACH (No route to host)", True), ("Read timed out", False),
                ("timeout", False), ("Connection reset", False), ("unexpected end of stream", False)):
    check(f"\"{t[:28]}\": " + ("it never left" if sure else "it may have arrived"), isinstance(why_not(t.encode()), Unsure) != sure)

# ================================================================ the Stump restarts
with rrc.lock:
    rrc.users[K]["nick"] = "firefly-1234"; rrc.key_registered.discard(K) if hasattr(rrc.key_registered, "discard") else rrc.key_registered.pop(K, None)
    rrc.boot = "b2"
check("the Stump restarted and forgot us: it has our name again", wait(lambda: rrc.users[K]["nick"] == "RodRod"), rrc.users[K])

# ================================================================ LoRa: in the order they were written
mesh = "mesh:" + rrc.node_lxmf
wait(lambda: (c.store.stump_node(key) or {}).get("lxmf") == rrc.node_lxmf)
c.store.upsert_stump_node(mesh, "mesh", rrc.node_lxmf, release="1.0.0-beta.161")
m = c.session(mesh)
api.settings_set(json.dumps({"stump_prefer": "lora"}))
c.can_reach = lambda a: True
c._wait_for_path = lambda h, wait=0: True
c.know_person(rrc.node_lxmf, rrc.node_ident.get_public_key().hex())
c._introduced.update([bob_addr, rrc.node_lxmf])
m._no_receipt = lambda nick: None
c.AWAY_WAIT_S, c.DIRECT_WAIT_S = 0.5, 5
out, slow, never, late = [], set(), set(), []
def outbound(x):
    x.pack(); text = x.content_as_string(); out.append((time.time(), text, x))
    ok = getattr(x, "_LXMessage__delivery_callback")
    if text in never: late.append(lambda: ok(x)); return
    threading.Timer(1.0 if text in slow else 0.02, lambda: ok(x)).start()
c.router.handle_outbound = outbound
cancelled = []
c.router.cancel_outbound = lambda i, *a: cancelled.append(i)

slow.add("A")
ids = [api.stump_send_dm(mesh, "bob", t) for t in "ABCD"]
check("several texts in a row, the first one slow: all delivered", wait(lambda: all(dm(i)["state"] == "delivered" for i in ids)), [dm(i)["state"] for i in ids])
check("...in the order they were written", [t for _, t, _ in out] == list("ABCD"), [t for _, t, _ in out])
check("...each one after the receipt of the last", out[1][0] - out[0][0] >= 0.9, out[1][0] - out[0][0])

out.clear(); never.update("EF")
ids = [api.stump_send_dm(mesh, "bob", t) for t in "EFG"]
check("two without a receipt don't hold the third", wait(lambda: dm(ids[2])["state"] == "delivered"), [dm(i)["state"] for i in ids])
check("...they say so", [dm(i)["state"] for i in ids[:2]] == ["unconfirmed"] * 2 and len(cancelled) == 2, [dm(i)["state"] for i in ids])
check("...the second waited less than the first", out[2][0] - out[1][0] < 2 < out[1][0] - out[0][0], [b[0] - a[0] for a, b in zip(out, out[1:])])
late[1]()
check("a receipt that comes late still counts", dm(ids[1])["state"] == "delivered" and dm(ids[0])["state"] == "unconfirmed", [dm(i) for i in ids[:2]])

never.clear(); first = out[0][2]
check("sent again over LoRa: the same row", api.stump_resend(mesh, "bob", ids[0]) == ids[0] and wait(lambda: dm(ids[0])["state"] == "delivered"), dm(ids[0]))
check("...and the same message, for LXMF too", out[-1][2].hash == first.hash and out[-1][2] is not first)
raw = e2e.unseal(bob, e2e.seal(c.identity, bob_pub, bob_addr, c.address, "E", dm(ids[0])["ts"]))
check("...and over Wi-Fi it would be that one again", bytes.fromhex(raw["message_hash"]) == first.hash if isinstance(raw["message_hash"], str)
      else raw["message_hash"] == first.hash, raw["message_hash"])

# ================================================================ a Stump's beacon, when its answer is lost
asked = []
T = RNS.Transport; before = T.request_path
T.request_path = staticmethod(lambda h, *a, **k: asked.append(bytes(h)))
st = RNS.Identity(); st_hash = RNS.Destination.hash(st, "lxmf", "delivery"); h = st_hash.hex()
RNS.Identity.remember(None, st_hash, st.get_public_key(), None)
beacon = stump.beacon_hash_for(st)
c._beacon_ask_at = 0
c._on_delivery_announce(st_hash, st, None)
def later():
    if h in c._beacon_again: c._beacon_again[h] = (0, c._beacon_again[h][1])
    c._beacon_ask_at = 0; c._ask_beacons_again()
check("someone new: asked once if they're a Stump", asked.count(beacon) == 1, asked.count(beacon))
c._beacon_ask_at = 0; c._ask_beacons_again()
check("...not again right away", asked.count(beacon) == 1)
for _ in range(4): later()
check("...once more later, and that's all: most people aren't Stumps", asked.count(beacon) == 2, asked.count(beacon))
c.store.upsert_stump_node("mesh:" + h, "mesh", h, name="Qwerty"); c._beacon_asked.discard(h); asked.clear()
c._on_delivery_announce(st_hash, st, None)
for _ in range(6): later()
check("a Stump in our list: up to three more times", asked.count(beacon) == 4, asked.count(beacon))
c._beacon_asked.discard(h); asked.clear(); c._beacon_ask_at = 0; c._on_delivery_announce(st_hash, st, None)
c.stumps[h] = ("Qwerty", "1"); later()
check("...and no more once it answered", asked.count(beacon) == 1 and h not in c._beacon_again, asked.count(beacon))
T.request_path = before

print("ALL DELIVERY TESTS PASSED" if fails == 0 else f"{fails} DELIVERY TEST(S) FAILED")
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

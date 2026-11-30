"""Entering a Stump over LoRa says "I'm here": one packet (Nov 17; Nov 29).

    python3 run_lora_here.py

A Stump keeps a LoRa client in its room 5 minutes after its last message (rrc_mesh
PEER_TIMEOUT), then stops sending it the room. Entering after 4 quiet minutes or more tells it
we're here. That was /names: a message, its proof, the Stump's answer and its proof, and a wait
for it, close to a minute to enter LaBuche at 800 m (Nov 29). Now it's a message with no text
(Stump 1.0.0-beta.91): one packet, no answer, the room shown at once. The list of who's there
is asked by hand (the refresh button). Past an hour's quiet the Stump has us in #lora-mesh and
doesn't say so: that's what FireFly shows.
"""
import json, os, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
from firefly import api, stump

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({str(detail)[:300]})" if detail and not ok else ""))
    fails += 0 if ok else 1

class L:
    def onEvent(self, s): pass
api.start(tempfile.mkdtemp(prefix="ff-here-"), None, None, L())
c = api._core
LX = "f7" * 16; K = "mesh:" + LX
c._on_stump_beacon(LX, "Bois", "Beta A", [], boot="h1", release="1.0.0-beta.91")
c.store.upsert_stump_node(K, "mesh", LX, name="Bois", last_seen=time.time())
sess = c.session(K)
sent, here = [], []
def spy(line, control=False):
    sent.append(line); sess.pipe.sent_at = time.time()
sess.pipe.send = spy
def here_spy(peer_hex):
    here.append(peer_hex)
c.here = here_spy
enter = lambda: json.loads(api.stump_verify(K, True))

g = enter()
check("entering a Stump over LoRa: in at once, no /auth", g["state"] == "ok" and "/auth" not in sent, (g, sent))
check("...\"I'm here\": one message with no text, to that Stump", here == [LX] and sent == [], (here, sent))
check("...no /names by itself, and nothing to wait for: the room shows at once",
      json.loads(api.stump_view(K)).get("checking_room") is False and sess.room == "lora-mesh", sess.room)

here.clear()
enter()
check("entering again within 4 minutes: nothing sent (still present)", here == [] and sent == [], (here, sent))

sess._handle(stump.parse_line("→ #bavard"))
check("(the Stump moves us to #bavard: followed)", sess.room == "bavard", sess.room)
check("...no /names by itself in the new room either", sent == [], sent)
sess.pipe.sent_at = time.time() - 5 * 60
enter()
check("entering after 5 quiet minutes: \"I'm here\" again; still the room we were in (the Stump keeps it an hour)",
      here == [LX] and sess.room == "bavard" and sent == [], (here, sess.room, sent))
here.clear()
sess.pipe.sent_at = time.time() - 2 * 3600
enter()
check("entering after more than an hour: the Stump has us in #lora-mesh and doesn't say so: shown at once",
      here == [LX] and sess.room == "lora-mesh", (here, sess.room))

api.stump_command(K, "/names")
check("the refresh button: /names, by hand", sent == ["/names"], sent)
sess._handle(stump.parse_line("#lora-mesh: carol, dave@gare"))
check("...its answer is the room's list", "carol" in sess.names.get("lora-mesh", []), sess.names)

sess._handle(stump.parse_line("→ #bavard"))
c._on_stump_beacon(LX, "Bois", "Beta A", [], boot="h2", release="1.0.0-beta.91")
check("the Stump restarted (it forgot our room): #lora-mesh", sess.room == "lora-mesh", sess.room)

row = next(r for r in json.loads(api.stump_nodes()) if r.get("group") == LX)
check("a Stump reached over LoRa only: no /admin address (the menu shows it greyed, Wi-Fi only)",
      row.get("admin") is None, row.get("admin"))

print("ALL PASS" if not fails else f"{fails} FAILED")
os._exit(1 if fails else 0)

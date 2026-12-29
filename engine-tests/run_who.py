"""Who's on a Stump, and in which room: over Wi-Fi (the poll's "people") and over LoRa.

    python3 run_who.py

Over LoRa, /names lists our own room only (#lora-mesh), so people in #main never showed. FireFly
asks /people first; a Stump that doesn't know it gets /names, then /rooms for the counts.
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
api.start(tempfile.mkdtemp(prefix="ff-who-"), None, None, L())
c = api._core
LX = "ef" * 16; K = "mesh:" + LX
c.store.upsert_stump_node(K, "mesh", LX, name="LaBuche", last_seen=time.time(), release="1.0.0-beta.158")
s = c.session(K); s.room = "lora-mesh"
sent = []
s.pipe.send = lambda line, control=False: sent.append(line)
view = lambda: json.loads(api.stump_view(K))
who = lambda: view()["who"]
lines = lambda: [l["body"] for l in view()["lines"]]

api.stump_ask_people(K)
check("asks for everyone first", sent == ["/people"] and who()["state"] == "asking", sent)
api.stump_ask_people(K)
check("a second tap doesn't ask again at once", sent == ["/people"], sent)
s.on_mesh_content("? /people — commande inconnue")
check("a Stump that doesn't know it: our room instead", sent[-1] == "/names" and who()["state"] == "asking", sent)
s.on_mesh_content("#lora-mesh: ~FireFlyAndroid, ~r36@LaBuche")
check("the room's people, and then the counts", sent[-1] == "/rooms" and who()["state"] == "ok" and who()["all"] is False
      and ["r36@LaBuche", "lora-mesh", 0] in who()["people"], (sent, who()))
s.on_mesh_content("#lora-mesh ·2\n#main ·3  Général")
check("...how many are in #main", any(r["name"] == "main" and r["count"] == 3 for r in view()["rooms"]), view()["rooms"])
check("none of it lands in the room", not any("commande inconnue" in x or "r36" in x for x in lines()), lines())
c.desk.answered(K, "rooms"); api.stump_ask_people(K)
check("next time it doesn't try /people again", sent[-1] == "/names", sent)
check("...and the last list stays while it's asked", who()["state"] == "asking" and ["r36@LaBuche", "lora-mesh", 0] in who()["people"], who())
c.store.upsert_stump_node(K, "mesh", LX, release="1.0.0-beta.159")
c.desk.cancel(K); api.stump_ask_people(K)
check("...until the Stump is updated", sent[-1] == "/people", sent)
s.on_mesh_content("[PEOPLE] #lora-mesh: FireFlyAndroid\n[PEOPLE] #main: firefly-121a, bob*\n[PEOPLE] #bavard: zoe@macOS")
check("everyone, with their room and who's away", who()["all"] is True and who()["people"] == [
      ["FireFlyAndroid", "lora-mesh", 0], ["firefly-121a", "main", 0], ["bob", "main", 1], ["zoe@macOS", "bavard", 0]], who())
check("...and nobody left out", who()["more"] == 0, who())
s.on_mesh_content("[PEOPLE] #lora-mesh: FireFlyAndroid\n[PEOPLE] #main: firefly-121a\n[PEOPLE] +12")
check("more than fits in the answer: how many aren't listed", who()["more"] == 12 and len(who()["people"]) == 2, who())
check("...and not as a line in the room", not any("PEOPLE" in x for x in lines()), lines())
s.on_mesh_content("? /people — commande inconnue"); api.stump_ask_people(K)
def later(secs): c.desk.items[(K, "people")]["sent"] -= secs
later(25)
check("20 s without an answer: slow, and still locked", who()["state"] == "slow" and len(who()["people"]) == 2, who())
later(70)
check("90 s: no answer, says so; the last list stays", who()["state"] == "no_answer" and len(who()["people"]) == 2, who())
s.on_mesh_content("[PEOPLE] #main: late")
check("...an answer after that is still taken", who()["state"] == "ok" and who()["people"] == [["late", "main", 0]], who())
sent.clear(); s.command("/names"); s.on_mesh_content("#lora-mesh: FireFlyAndroid")
check("/names typed by hand still shows in the room", any("FireFlyAndroid" in x for x in lines()) and "/rooms" not in sent, (lines(), sent))

print("ALL WHO TESTS PASSED" if fails == 0 else f"{fails} WHO TEST(S) FAILED")
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

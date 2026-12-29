"""Opening a Stump over LoRa: one question for everything, one question at a time (29 Dec).

    python3 run_sync_lora.py

claude/design-sync-over-lora.md. /sync (Stump 1.0.0-beta.163) takes the place of "I'm here": people,
rooms, billboard and the rule for voice notes, less what the app has already. The Stump's answers are
written here as its rrc_mesh._sync_answer writes them. Then the queue: what waits, what goes first.
"""
import json, os, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
from firefly import api, stump
from firefly.asking import Desk

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({str(detail)[:500]})" if detail and not ok else ""))
    fails += 0 if ok else 1
def wait(cond, secs=6):
    t = time.time()
    while time.time() - t < secs:
        if cond(): return True
        time.sleep(0.05)
    return False
class L:
    def onEvent(self, s): pass
home = tempfile.mkdtemp(prefix="ff-sync-")
api.start(home, None, None, L())
c = api._core
Desk.TICK_S = 0.05
announced = []
def announce(): announced.append(1); c.last_announce = time.time()
c.announce = announce
sent, here = [], []
c.here = lambda h: here.append(h)
def a_stump(byte, name, beta):
    h = byte * 16; k = "mesh:" + h
    c.store.upsert_stump_node(k, "mesh", h, name=name, last_seen=time.time(), release=f"1.0.0-beta.{beta}")
    s = c.session(k)
    def send(line, control=False): s.pipe.sent_at = time.time(); sent.append((name, line))
    s.pipe.send = send
    return k, s
K, s = a_stump("a1", "LaBuche", 163)
view = lambda k=K: json.loads(api.stump_view(k))
board = lambda: json.loads(api.stump_board_lora_view(K))
enter = lambda k=K: json.loads(api.stump_verify(k, True))
def quiet(sess=s, mins=5):
    """Nothing said for a while."""
    sess.pipe.sent_at = time.time() - mins * 60; sess.synced_at = min(sess.synced_at, time.time() - mins * 60); sent.clear(); here.clear()
def older(what, secs, key=K): c.desk.items[(key, what)]["sent"] -= secs
def rows(): return [l["body"] for l in view()["lines"]]

# ================================================================ the first time
check("never asked: nothing loaded yet", view()["who"]["state"] == "idle" and view()["rooms_ask"] == "idle" and view()["sync"] is None, view()["who"])
c.last_announce = 0
g = enter()
check("opening a Stump: in at once, nothing to wait for", g["state"] == "ok" and view()["checking_room"] is False, g)
check("...one question, in place of \"I'm here\"", sent == [("LaBuche", "/sync - - -")] and here == [], (sent, here))
check("...our announce first: the Stump may not know us", len(announced) == 1, announced)
check("...the chat says what's on its way", view()["sync"] == {"state": "asking", "people": False, "rooms": False, "board": False}
      and view()["who"]["state"] == "asking" and view()["refreshing"], view()["sync"])
api.stump_ask_people(K); api.stump_refresh_rooms(K); enter()
check("who's here, refresh, opening it again meanwhile: nothing more is sent", len(sent) == 1, sent)
s.on_mesh_content("[SYNC] #main off p=1a2b3c r=4d5e6f b=0a1b2c\n[PEOPLE] #main: ann, bob*\n[PEOPLE] #tea: zoe@macOS\n[PEOPLE] +12")
v = view()
check("the first message: who's here, with their room", v["who"]["state"] == "ok" and v["who"]["more"] == 12
      and v["who"]["people"] == [["ann", "main", 0], ["bob", "main", 1], ["zoe@macOS", "tea", 0]], v["who"])
check("...our room, and the voice rule", v["room"] == "main" and c.voice_rule(K) == "off", (v["room"], c.voice_rule(K)))
check("...people \u2713, the rest still coming", v["sync"] == {"state": "asking", "people": True, "rooms": False, "board": False}, v["sync"])
s.on_mesh_content("[ROOMS 4d5e6f] #main 3, #vip[hybrid] 1, #lora-mesh[LoRa] 0\n[BOARD 0a1b2c] 12 #123456 Vélo à vendre")
v = view()
check("the second: the rooms, with how many are in each", [(r["name"], r["count"], r["tier"]) for r in v["rooms"]]
      == [("lora-mesh", 0, "LoRa"), ("main", 3, "open"), ("vip", 1, "hybrid")], v["rooms"])
check("...the billboard: how many, the newest", (board()["count"], board()["newest"], board()["news"]) == (12, "Vélo à vendre", True), board())
check("...all there: nothing more to say, buttons active", v["sync"] is None and not v["refreshing"] and v["rooms_ask"] == "ok", v["sync"])
check("...none of it as a line in the room", not any("[" in x for x in rows()), rows())

# ================================================================ again
announced.clear(); c.last_announce = time.time() - 600
sent.clear(); enter()
check("opened again within 4 minutes: nothing sent", sent == [], sent)
quiet(); enter()
check("later: with what we have", sent == [("LaBuche", "/sync 1a2b3c 4d5e6f 0a1b2c")], sent)
check("...no announce: it wrote to us a few minutes ago", announced == [], announced)
at = s.who["at"] = s.parts["people"]["at"] = time.time() - 500
check("...the last list shows meanwhile, with its time", view()["who"]["state"] == "asking" and len(view()["who"]["people"]) == 3
      and view()["who"]["at"] == at, view()["who"])
s.on_mesh_content("[SYNC] #main codec2 p=1a2b3c r=4d5e6f b=0a1b2c")
check("nothing changed: one line, everything is as of now", view()["sync"] is None and view()["who"]["at"] > at + 400
      and len(view()["who"]["people"]) == 3 and len(view()["rooms"]) == 3, view()["who"])
check("...the voice rule changed, taken", c.voice_rule(K) == "codec2")
quiet(); enter()
s.on_mesh_content("[SYNC] #tea codec2 p=1a2b3c r=4d5e6f b=ffffff\n[BOARD ffffff] 0")
check("an empty billboard: nothing to ask for", board()["state"] == "empty" and board()["fresh"], board())
check("everything in one message, one part changed", view()["sync"] is None and view()["room"] == "tea" and board()["count"] == 0 and not board()["news"], board())

# ================================================================ lost, late, too often
quiet(); s.SYNC_REST_S = 0.3; enter()
s.on_mesh_content("[SYNC] #main codec2 p=222222 r=333333 b=444444\n[PEOPLE] #main: ann")
check("the second message lost: asked for by what came", wait(lambda: len(sent) == 2) and sent[1][1] == "/sync 222222 4d5e6f ffffff", sent)
s.on_mesh_content("[SYNC] #main codec2 p=222222 r=333333 b=444444\n[ROOMS 333333] #main 1, +2\n[BOARD 444444] 1 #900009 Soupe")
check("...then it's all there; rooms not listed are kept", view()["sync"] is None and len(view()["rooms"]) == 3 and len(sent) == 2, (view()["sync"], view()["rooms"]))
time.sleep(0.5)
check("...and no more questions", len(sent) == 2, sent)
quiet(); enter()
s.on_mesh_content("[ROOMS 555555] #main 4\n[BOARD 666666] 2 #100010 Pain")
check("the first message lost: the second is taken, the first asked for", view()["rooms"][0]["count"] == 4
      and wait(lambda: len(sent) == 2) and sent[1][1] == "/sync 222222 555555 666666", sent)
s.on_mesh_content("[SYNC] #main codec2 p=777777 r=555555 b=666666\n[PEOPLE] #main: ann, cam")
check("...and here", view()["sync"] is None and len(view()["who"]["people"]) == 2, view()["who"])
quiet(); s.SYNC_AGAIN_S = 0.3; enter(); s.on_mesh_content("[SYNC] ?")
check("\"later\": it stays locked, and asks again by itself", view()["who"]["state"] == "asking" and wait(lambda: len(sent) == 2), sent)
s.on_mesh_content("[SYNC] #main codec2 p=777777 r=555555 b=666666")
s.SYNC_REST_S = 15
quiet(); announced.clear(); c.last_announce = time.time() - 600; enter(); older("sync", 25); s.sync_sent_at -= 25
check("20 s with nothing: slow, still locked", view()["who"]["state"] == "slow" and view()["sync"]["state"] == "slow", view()["who"])
check("...our announce, once: it may have lost our route", wait(lambda: announced == [1]) and not wait(lambda: len(announced) > 1, 0.4), announced)
older("sync", 70)
check("90 s: no answer, the last lists stay, the buttons active", view()["who"]["state"] == "no_answer" and len(view()["who"]["people"]) == 2
      and not view()["refreshing"] and view()["rooms_ask"] == "no_answer" and view()["sync"]["state"] == "no_answer", view()["who"])
s.on_mesh_content("[SYNC] #main codec2 p=888888 r=555555 b=666666\n[PEOPLE] #main: ann, cam, dee")
check("...an answer after that is still taken", view()["who"]["state"] == "ok" and len(view()["who"]["people"]) == 3 and view()["sync"] is None, view()["who"])

# ================================================================ whose word it is
quiet(); enter()
s.on_mesh_content("[SYNC] #trap opus p=999999 r=999999 b=999999\n[PEOPLE] #trap: nobody", verified=False)
check("not signed by the Stump: nothing is taken", view()["room"] == "main" and len(view()["who"]["people"]) == 3 and c.voice_rule(K) == "codec2", view()["room"])
s.on_mesh_content("<mallory> hi\n[SYNC] #trap opus p=999999 r=999999 b=999999", title="#main")
check("...nor from a room", view()["room"] == "main" and c.voice_rule(K) == "codec2")
s.on_mesh_content("[SYNC] #main codec2 p=888888 r=555555 b=-")
check("no billboard on this Stump: said", board()["state"] == "off" and view()["sync"] is None, board())
quiet(); enter(); s.on_mesh_content("[SYNC] #main codec2 p=888888 r=555555 b=101010\n[BOARD 101010] 1 #110011 Back")
check("...switched on again: it can be opened", board()["state"] == "idle" and board()["news"], board())
quiet(); api.stump_join(K, "tea"); c._wrote_at = 0; enter(); s.on_mesh_content("[SYNC] #main codec2 p=888888 r=555555 b=101010")
check("a /join on its way: the room it says is the one before", view()["joining"] == "tea" and view()["room"] == "main")
s.on_mesh_content("\u2192 #tea"); check("...then we're in it", view()["room"] == "tea")
s.on_mesh_content("[SYNC] #main codec2 p=888888 r=555555 b=101010")
check("...the same answer once more, late: we stay there", view()["room"] == "tea", view()["room"])

# ================================================================ the billboard's list
sent.clear(); api.stump_board_lora(K); s.on_mesh_content("#110011 Back\n#100010 Pain")
check("the list, asked for by hand: as of now, nothing new in it", [p["id"] for p in board()["posts"]] == ["110011", "100010"] and board()["fresh"] and not board()["news"], board())
quiet(); enter(); s.on_mesh_content("[SYNC] #tea codec2 p=888888 r=555555 b=202020\n[BOARD 202020] 2 #120012 Chaises")
check("a new notice since: the icon says so, the list says it's older", board()["news"] and not board()["fresh"] and board()["newest"] == "Chaises", board())

quiet(); enter(); t = time.time(); s.on_mesh_content("[SYNC] #tea codec2 p=888888 r=555555 b=202020")
c.store.keep_part(K, "notices", "202020", t - 900, board()["posts"]); s.board_lora.update(hash="202020", at=t - 900)
check("the list we have is still the one there: as of now", board()["fresh"] and board()["at"] >= t - 1, board())
s.board_lora["hash"] = "old"

# ================================================================ a Stump that restarts
c.last_announce = time.time() - 600; announced.clear(); sent.clear(); s.pipe.sent_at = time.time() - 30
s.peer_restarted(); enter()
check("the Stump restarted: opening it asks again, after our announce", announced == [1] and sent[-1][1].startswith("/sync "), (announced, sent))
s.on_mesh_content("[SYNC] #tea codec2 p=888888 r=555555 b=202020")

# ================================================================ after a restart of the app
c.sessions.clear(); c.desk.items.clear()
s = c.session(K); v = view()
check("the app restarted: the last lists show at once, with their time", len(v["who"]["people"]) == 3 and v["who"]["at"] > 0 and v["who"]["state"] == "ok"
      and [p["id"] for p in board()["posts"]] == ["110011", "100010"] and board()["newest"] == "Chaises", v["who"])
s.pipe.send = lambda line, control=False: sent.append(("LaBuche", line)); s.pipe.sent_at = 0; sent.clear(); enter()
check("...and /sync says what we have", sent == [("LaBuche", "/sync 888888 555555 202020")], sent)
s.on_mesh_content("[SYNC] #tea codec2 p=888888 r=555555 b=202020")

# ================================================================ older Stumps
K2, old = a_stump("b2", "Qwerty", 162)
c.desk.HOLD_OTHERS_S = 0; sent.clear(); old.pipe.sent_at = 0; enter(K2)
check("up to beta.162: \"I'm here\", as before", here[-1:] == ["b2" * 16] and sent == [], (here, sent))
api.stump_ask_people(K2); api.stump_refresh_rooms(K2)
check("...who's here, then the rooms: the second waits its turn", sent == [("Qwerty", "/people")] and view(K2)["rooms_ask"] == "queued", sent)
old.on_mesh_content("[PEOPLE] #main: bob")
check("...until the first is answered", sent[-1] == ("Qwerty", "/rooms") and view(K2)["rooms_ask"] == "asking", sent)
old.on_mesh_content("#main ·1\n#tea ·0")
check("...and that one", view(K2)["rooms_ask"] == "ok" and view(K2)["who"]["state"] == "ok" and not view(K2)["refreshing"])
c.store.upsert_stump_node(K2, "mesh", "b2" * 16, release="1.0.0-beta.163"); old.pipe.sent_at = 0; sent.clear(); enter(K2)
old.on_mesh_content("? /sync — commande inconnue")
check("one that doesn't know it after all: /people", [x[1] for x in sent] == ["/sync - - -", "/people"], sent)
old.on_mesh_content("[PEOPLE] #main: bob"); api.stump_ask_people(K2)
check("...from then on", sent[-1][1] == "/people" and len(sent) == 3, sent)
c.desk.cancel(K2)

# ================================================================ one radio
c.desk.HOLD_OTHERS_S = 20; sent.clear()
api.stump_ask_people(K); api.stump_ask_people(K2); api.stump_board_lora_item(K, "110011")
check("two Stumps, one radio: one question at a time", len(sent) == 1 and view(K2)["who"]["state"] == "queued", sent)
older("sync", 21); c.desk.turn()
check("...one that isn't answering holds the other one 20 s", sent[1:] == [("Qwerty", "/people")] and board()["notices"] == {"110011": "queued"}, sent)
older("sync", 25); older("people", 21, K2); c.desk.turn()
check("...and its own next question 45 s", sent[2:] == [("LaBuche", "/board 110011")], sent)
c.desk.cancel(K); c.desk.cancel(K2); sent.clear()

class Lxm: state = None
c.outbound[777] = Lxm(); c.wrote()                       # a line of ours, not received yet
api.stump_ask_people(K)
check("a message someone wrote goes first", sent == [] and view()["who"]["state"] == "queued", sent)
c.outbound.pop(777)
check("...then the question", wait(lambda: len(sent) == 1), sent)
c.desk.cancel(K); sent.clear(); c.outbound[778] = Lxm(); c.wrote(); c._wrote_at -= 31
api.stump_ask_people(K)
check("...it waits 30 s at most", len(sent) == 1, sent)
c.outbound.clear(); c.desk.cancel(K); sent.clear()

api.stump_ask_people(K)
json.loads(api.stump_dm_e2e(K, "nil"))
check("opening a conversation: whose key it is waits its turn too", [x[1] for x in sent][1:] == [] and json.loads(api.stump_dm_e2e(K, "nil"))["why"] == "queued", (sent, api.stump_dm_e2e(K, "nil")))
api.stump_send_dm(K, "nil", "salut")
check("...a message to them doesn't: it's asked at once", wait(lambda: sent[-1][1] == "/key nil"), sent)
check("...once", [x[1] for x in sent].count("/key nil") == 1, sent)
s.on_mesh_content("[KEY] nil -")
check("...then the message goes, before anything else asked", wait(lambda: sent[-1][1].startswith("/msg nil salut")), sent)

# ================================================================ asking who someone is isn't visiting
from firefly.stump_session import MeshPipe
class Sends:
    def send(self, *a, **k): return 1
    def here(self, h): pass
pipe = MeshPipe(Sends(), "c3" * 16)
pipe.send("/key bob")
check("/key doesn't count as being there: opening that Stump still says \"I'm here\"", pipe.sent_at == 0.0, pipe.sent_at)
pipe.send("/people"); check("...anything else does", time.time() - pipe.sent_at < 1)

# ================================================================ over Wi-Fi: a short loading screen
W = "wifi:http://127.0.0.1:9"; w = c.session(W); w.pipe.stop(); opening = lambda: json.loads(api.stump_opening(W))
starting = {"ready": False, "stumps": [["LaBuche", True], ["macOS", False]]}; asked_of = []
def call(method, path, body=None, timeout_ms=0, **k):
    asked_of.append(path); return 200, json.dumps(starting).encode()
w.pipe._call = call; w.polled_at = time.time()
check("the Stump is starting: whom it's meeting, and we wait", opening() == {"done": False, "stumps": [["LaBuche", True], ["macOS", False]]}, asked_of)
starting = {"ready": True, "stumps": []}
check("...it's ready: in", opening() == {"done": True, "stumps": []})
w.polled_at = 0; starting = {"ready": True}; first = opening()
check("no lists yet: a moment", first["done"] is False, first)
w.polled_at = time.time(); check("...they came: in", opening()["done"])
w.polled_at = 0; opening(); w.opening_at -= 7
check("...or not: in all the same", opening()["done"])
starting = {"ready": False, "stumps": []}; opening(); w.opening_at -= 31
check("...30 s at most", opening()["done"])
w.pipe._call = lambda *a, **k: (404, b"not found"); w.polled_at = time.time()
check("an older Stump doesn't say: in", opening()["done"])
check("over LoRa: never", json.loads(api.stump_opening(K)) == {"done": True, "stumps": []})

# ================================================================ quiet
check("a Stump removed: what it told us goes too", api.stump_remove(K) is None and c.store.parts(K) == {}, c.store.parts(K))

print("ALL SYNC TESTS PASSED" if fails == 0 else f"{fails} SYNC TEST(S) FAILED")
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

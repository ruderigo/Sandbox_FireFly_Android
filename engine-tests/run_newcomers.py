"""Someone we never wrote with writes first: in their Stump's conversation, not in Chats (29 Dec).

    python3 run_newcomers.py

claude/memo-dm-in-chats.md: a new guest in a browser writes to the phone over LoRa. The phone asks
the Stump who has that name; only its signed answer counts, and only with this very address. Real
LXMF messages, signed; what the phone sends is caught: no radio.
"""
import json, os, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
import RNS
from RNS.vendor import umsgpack
from LXMF.LXMessage import LXMessage
from firefly import api, e2e
from firefly.newcomers import Newcomers
from firefly.stump_session import StumpSession

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({str(detail)[:500]})" if detail and not ok else ""))
    fails += 0 if ok else 1
def wait(cond, secs=10):
    t = time.time()
    while time.time() - t < secs:
        if cond(): return True
        time.sleep(0.05)
    return False
events = []
class L:
    def onEvent(self, s): events.append(json.loads(s))
api.start(tempfile.mkdtemp(prefix="ff-new-"), None, None, L())
c = api._core
api.settings_set(json.dumps({"display_name": "RodRod", "stump_prefer": "lora"}))
c.can_reach = lambda a: True
c._wait_for_path = lambda h, wait=0: True
def recall(h, wait=0):
    t = time.time()
    while time.time() - t < min(wait, 2):
        i = RNS.Identity.recall(h)
        if i: return i
        time.sleep(0.05)
    return RNS.Identity.recall(h)
c._recall = recall
Newcomers.BURST = 1000; c.newcomers._tokens = 1000.0          # (the limit has its own check, at the end)

asked = {}                                      # Stump -> what it was sent
def a_stump(byte, name, beta=162, used=True):
    return a_stump_at(byte * 16, name, beta, used)
def a_stump_at(h, name, beta=162, used=True):
    k = "mesh:" + h
    c.store.upsert_stump_node(k, "mesh", h, name=name, last_seen=time.time(), release=f"1.0.0-beta.{beta}",
                              **({"nick": "RodRod", "room": "main"} if used else {}))
    s = c.session(k); asked[name] = []
    s.pipe.send = lambda line, control=False: asked[name].append(line)
    return k, s
K1, labuche = a_stump("a1", "LaBuche")

PAGE, APP = (lambda n: umsgpack.packb([n.encode(), None, []])), (lambda n: umsgpack.packb([n.encode(), None, ["x"]]))
class Person:
    def __init__(self, nick, page=True, announced=True):
        self.i, self.nick, self.data = RNS.Identity(), nick, (PAGE if page else APP)(nick)
        self.addr = e2e.addr_for(self.i.get_public_key().hex())
        c._introduced.add(self.addr)
        if announced: self.announce()
    def announce(self):
        RNS.Identity.remember(None, bytes.fromhex(self.addr), self.i.get_public_key(), self.data)
        c._on_delivery_announce(bytes.fromhex(self.addr), self.i, self.data)
    def write(self, text, fields=None, ts=None, signer=None):
        """What arrives at the phone from them, as LXMF unpacks it."""
        to, me = bytes.fromhex(c.address), bytes.fromhex(self.addr)
        payload = umsgpack.packb([ts or time.time(), b"", text.encode(), fields or {}])
        part = to + me + payload
        sig = (signer or self.i).sign(part + RNS.Identity.full_hash(part))
        c._on_message(LXMessage.unpack_from_bytes(to + me + sig + payload, LXMessage.OPPORTUNISTIC))
def chats(): return {x["peer"]: x for x in json.loads(api.conversations())}
def chat(p): return [m["content"] for m in json.loads(api.messages(p.addr))]
def dms(k, nick): return [m["body"] for m in json.loads(api.stump_dm_thread(k, nick))]
def who(p): return json.loads(api.peer_who(p.addr))
def told(kind): return [e for e in events if e["type"] == kind]
def says(s, nick, p, where="page"): s.on_mesh_content(f"[KEY] {nick} {p.addr} {where}")

# ================================================================ the memo's first check
alice = Person("alice")
alice.write("hello, it's alice")
check("a new guest writes first: the Stump is asked who that is", wait(lambda: asked["LaBuche"] == ["/key alice"]), asked)
check("...meanwhile it's readable, and says it's being asked", chat(alice) == ["hello, it's alice"] and chats()[alice.addr]["who"] == "asking", chats())
check("...the chat knows not to offer an answer there", who(alice)["state"] == "asking" and who(alice)["stump"] == "LaBuche", who(alice))
alice.write("anyone?")
time.sleep(0.3)
check("...a second message asks nothing more", asked["LaBuche"] == ["/key alice"], asked)
check("...no notification as a peer's", not told("message"), events)
says(labuche, "alice", alice)
check("the Stump gives the same address: in its conversation with alice", wait(lambda: dms(K1, "alice") == ["hello, it's alice", "anyone?"]), dms(K1, "alice"))
check("...nothing left in Chats", alice.addr not in chats() and not chat(alice), chats())
check("...nor among the people there", alice.addr not in {p["hash"] for p in json.loads(api.peers())})
check("...one notification each, for that conversation", wait(lambda: [(e["nick"], e["text"], e["node"]) for e in told("stump_dm")]
      == [("alice", "hello, it's alice", K1), ("alice", "anyone?", K1)]) and not told("message"), events)
t = [x for x in json.loads(api.stump_view(K1)).get("dms", json.loads(api.stump_dms(K1)) if hasattr(api, "stump_dms") else []) if x["nick"] == "alice"]
check("...unread, its last message shown", not t or (t[0]["unread"] == 2 and t[0]["body"] == "anyone?"), t)
check("a chat still open on her address leads there", who(alice) == {"state": "stump", "node": K1, "nick": "alice", "stump": "LaBuche"}, who(alice))
alice.write("and now?")
check("her next message goes straight there, nothing asked", dms(K1, "alice")[-1:] == ["and now?"] and len(asked["LaBuche"]) == 1, asked)
check("...sealed, as its padlock says", json.loads(api.stump_dm_e2e(K1, "alice"))["state"] == "locked")

# ================================================================ before the announce
events.clear(); bea = Person("bea", announced=False)
bea.write("first")
check("a message before its writer's announce: unchecked, in Chats for now", [m["verified"] for m in json.loads(api.messages(bea.addr))] == [0])
check("...nobody is asked yet", "/key bea" not in asked["LaBuche"], asked)
bea.announce()
check("...once announced, its signature is checked and the Stump asked", wait(lambda: "/key bea" in asked["LaBuche"])
      and [m["verified"] for m in json.loads(api.messages(bea.addr))] == [1], json.loads(api.messages(bea.addr)))
says(labuche, "bea", bea)
check("...then it's in the Stump's conversation", wait(lambda: dms(K1, "bea") == ["first"]) and bea.addr not in chats(), chats())

events.clear(); eve, mallory = Person("eve", announced=False), RNS.Identity()
eve.write("not from eve", signer=mallory); eve.announce()
check("a forged one: nobody is asked, it stays unchecked in Chats", wait(lambda: told("message")) and "/key eve" not in asked["LaBuche"]
      and [m["verified"] for m in json.loads(api.messages(eve.addr))] == [0], (asked, chat(eve)))

# ================================================================ behind another Stump
K2, qwerty = a_stump("b2", "Qwerty", used=False)
asked["LaBuche"].clear(); zoe = Person("zoe")
zoe.write("from the other one")
check("someone behind another Stump: ours is asked first", wait(lambda: asked["LaBuche"] == ["/key zoe"]) and not asked["Qwerty"], asked)
labuche.on_mesh_content("[KEY] zoe -")
check("...it doesn't know her: the other one is", wait(lambda: asked["Qwerty"] == ["/key zoe"]), asked)
says(qwerty, "zoe", zoe)
check("...and it's in that one's conversation", wait(lambda: dms(K2, "zoe") == ["from the other one"]) and zoe.addr not in chats(), (dms(K2, "zoe"), chats()))
c.store.upsert_stump_node(K1, "mesh", "a1" * 16, users=["RodRod", "Yan@Qwerty"])
asked["LaBuche"].clear(); asked["Qwerty"].clear(); yan = Person("Yan")
yan.write("salut")
check("listed as a neighbour's: asked by that name", wait(lambda: asked["LaBuche"] == ["/key Yan@Qwerty"]) and not asked["Qwerty"], asked)
says(labuche, "Yan@Qwerty", yan)
check("...filed under it", wait(lambda: dms(K1, "Yan@Qwerty") == ["salut"]), dms(K1, "Yan@Qwerty"))

# ================================================================ a real peer
asked["LaBuche"].clear(); asked["Qwerty"].clear(); events.clear()
paul = Person("Paul", page=False)
paul.write("hi, Sideband here")
check("a real peer who isn't at a Stump: in Chats, told at once", chat(paul) == ["hi, Sideband here"] and len(told("message")) == 1, events)
time.sleep(0.4)
check("...nobody is asked", not asked["LaBuche"] and not asked["Qwerty"] and who(paul)["state"] == "", asked)
c.store.upsert_stump_node(K1, "mesh", "a1" * 16, users=["RodRod", "rosa", "~max"])
rosa = Person("rosa", page=False); rosa.write("from my app")
check("someone in an app whose name the Stump lists: it's asked", wait(lambda: asked["LaBuche"] == ["/key rosa"]), asked)
says(labuche, "rosa", rosa, "app")
check("...and it's them: in the Stump's conversation", wait(lambda: dms(K1, "rosa") == ["from my app"]) and rosa.addr not in chats(), chats())
asked["LaBuche"].clear(); mx = Person("max", page=False)
c.store.add_message(mx.addr, True, "we talk here", "delivered"); mx.write("yes")
time.sleep(0.4)
check("a friend we already talk with in Chats stays there", chat(mx) == ["we talk here", "yes"] and not asked["LaBuche"], (chat(mx), asked))

# ================================================================ someone else's name
events.clear(); asked["LaBuche"].clear(); asked["Qwerty"].clear()
def forget(s, nick): s.key_asked[nick]["at"] -= 100          # (asked within the last minute: not asked again)
forget(labuche, "alice"); fake = Person("alice")
fake.write("I'm alice, trust me")
check("a stranger who calls himself alice: the Stump is asked", wait(lambda: asked["LaBuche"] == ["/key alice"]), asked)
says(labuche, "alice", alice)
wait(lambda: asked["Qwerty"]); qwerty.on_mesh_content("[KEY] alice -")
check("...alice has another address: he stays in Chats", wait(lambda: len(told("message")) == 1) and chat(fake) == ["I'm alice, trust me"], events)
check("...her conversation has nothing of his", "I'm alice, trust me" not in dms(K1, "alice"), dms(K1, "alice"))
check("...and writing to alice still goes to her", c.store.stump_key(K1, "alice")["addr"] == alice.addr)

# ================================================================ a new key for a known name
events.clear(); asked["LaBuche"].clear(); bea2 = Person("bea"); forget(labuche, "bea")
bea2.write("new browser"); wait(lambda: asked["LaBuche"] == ["/key bea"]); says(labuche, "bea", bea2)
check("a known name with another key: not in her conversation by itself", wait(lambda: who(bea2)["state"] == "changed")
      and "new browser" not in dms(K1, "bea") and chat(bea2) == ["new browser"], (who(bea2), dms(K1, "bea")))
check("...which says that her key changed", json.loads(api.stump_dm_e2e(K1, "bea"))["state"] == "changed")
api.stump_dm_trust(K1, "bea", bea2.i.get_public_key().hex())
check("...once it's taken, the message is there", dms(K1, "bea")[-1:] == ["new browser"] and bea2.addr not in chats(), dms(K1, "bea"))

# ================================================================ no answer
c.store.upsert_stump_node(K2, "mesh", "b2" * 16, release="1.0.0-beta.150")          # (can't be asked)
events.clear(); asked["LaBuche"].clear(); StumpSession.KEY_WAIT_S = 0.5
kim = Person("kim"); kim.write("anybody?")
check("no answer from the Stump: in Chats, and told", wait(lambda: len(told("message")) == 1) and chat(kim) == ["anybody?"] and who(kim)["state"] == "", (events, who(kim)))
c.send = lambda peer, text, *a, **k: c.store.add_message(peer, True, text, "delivered")
api.send(kim.addr, "yes, me")
says(labuche, "kim", kim)
check("...an answer that comes late still puts it in its place, our reply too", wait(lambda: dms(K1, "kim") == ["anybody?", "yes, me"]) and kim.addr not in chats(), dms(K1, "kim"))
StumpSession.KEY_WAIT_S = 20
events.clear(); Newcomers.NOTICE_S = 0.5; lea = Person("lea"); lea.write("slow radio")
check("a slow answer doesn't hold the notification back for long", wait(lambda: len(told("message")) == 1, 3), events)
says(labuche, "lea", lea); wait(lambda: dms(K1, "lea"))
check("...and it isn't given twice", dms(K1, "lea") == ["slow radio"] and len(told("message") + told("stump_dm")) == 1, events)
Newcomers.NOTICE_S = 30

# ================================================================ writing to someone in a browser from the people list
asked["LaBuche"].clear(); ned = Person("ned"); api.peer_opened(ned.addr)
check("opening the chat of a browser's address asks too, before anything is written", wait(lambda: asked["LaBuche"] == ["/key ned"]) and who(ned)["state"] == "asking", asked)
says(labuche, "ned", ned)
check("...and leads to the Stump's conversation", wait(lambda: who(ned)["state"] == "stump" and who(ned)["nick"] == "ned"), who(ned))
asked["LaBuche"].clear(); api.peer_opened(paul.addr); time.sleep(0.3)
check("...a real peer's doesn't", not asked["LaBuche"], asked)

uma = Person("uma"); c.store.remember_stump_key(K1, "uma", uma.i.get_public_key().hex(), uma.addr)
c.store.add_message(uma.addr, False, "from last week", "received", ts=time.time() - 9e5)
c.store.add_message(uma.addr, True, "answered in Chats", "delivered", ts=time.time() - 8e5)
c.store.add_message(rosa.addr, True, "to an app", "delivered")
c.file_known_people()
check("what was in Chats from before, with someone in a browser: moved when the app starts", dms(K1, "uma") == ["from last week", "answered in Chats"]
      and uma.addr not in chats(), (dms(K1, "uma"), chats().get(uma.addr)))
check("...with someone in an app: left there", chat(rosa) == ["to an app"], chat(rosa))

# ================================================================ a voice note in pieces, meanwhile
C2 = open(os.path.join(HERE, "kristoff_1200.c2"), "rb").read()
cut = e2e.cut_note(4, C2, 321); events.clear(); asked["LaBuche"].clear(); at = time.time()
ola = Person("ola"); ola.write(*cut[0], ts=at); ola.write(*cut[1], ts=at + 1)
wait(lambda: asked["LaBuche"] == ["/key ola"]); says(labuche, "ola", ola)
check("a voice note still coming in pieces moves too", wait(lambda: [m["reason"] for m in json.loads(api.stump_dm_thread(K1, "ola"))] == ["2/3"]) and ola.addr not in chats(), json.loads(api.stump_dm_thread(K1, "ola")))
ola.write(*cut[2], ts=at + 2)
n = json.loads(api.stump_dm_thread(K1, "ola"))
check("...and is finished there", len(n) == 1 and n[0]["state"] == "received" and api.stump_dm_audio(n[0]["id"]) == C2, n)

# ================================================================ limits
c.stump_blocks = lambda k, nick: nick == "pest"
events.clear(); pest = Person("pest"); pest.write("buy this"); wait(lambda: "/key pest" in asked["LaBuche"]); says(labuche, "pest", pest)
check("someone blocked at the Stump: dropped, no notification", wait(lambda: pest.addr not in chats()) and not dms(K1, "pest") and not told("message") + told("stump_dm"), (events, chats().get(pest.addr)))
Newcomers.BURST = 5; c.newcomers._tokens = 5.0; asked["LaBuche"].clear(); events.clear()
crowd = [Person(f"g{i}") for i in range(9)]
for p in crowd: p.write("hi")
wait(lambda: asked["LaBuche"]); time.sleep(0.5)
check("a crowd of strangers: one question at a time", len(asked["LaBuche"]) == 1, asked["LaBuche"])
c.desk.HOLD_S = 0; wait(lambda: len(asked["LaBuche"]) >= 5); time.sleep(0.8)
check("...five in all, not nine", len(asked["LaBuche"]) == 5, asked["LaBuche"])
check("...the others are in Chats, told", len(told("message")) == 4, len(told("message")))

# ================================================================ who's writing, inside the message (beta.164)
Newcomers.BURST = 1000; c.newcomers._tokens = 1000.0; c.desk.HOLD_OTHERS_S = 0
del c.stump_blocks                              # (the real one again)
stump_id = RNS.Identity(); L3 = e2e.addr_for(stump_id.get_public_key().hex())
K3, mac = a_stump_at(L3, "macOS", 164)
RNS.Identity.remember(None, bytes.fromhex(L3), stump_id.get_public_key(), None)
def at(p, name=None, by=stump_id, reader=None, stump=L3, text=None):
    """What the page puts in its message (letters.at_stamp, e2e.js atField)."""
    name = name or p.nick
    return {0xFB: "at", 0xFC: [name.encode(), bytes.fromhex(stump), by.sign(text or f"stump-at:{p.addr}:{reader or c.address}:{name}".encode())]}
def quiet():
    for k in (K1, K2, K3): c.desk.cancel(k)
    events.clear()
    for x in asked.values(): x.clear()
def nobody(secs=0.6): time.sleep(secs); return not any(asked.values())
quiet(); gil = Person("Gil"); gil.write("I'm at macOS", at(gil))
check("their message says where they are: in that Stump's conversation at once", dms(K3, "Gil") == ["I'm at macOS"], (dms(K3, "Gil"), chats().keys()))
check("...nothing asked, never in Chats, told once as the Stump's", nobody() and gil.addr not in chats()
      and [(e["nick"], e["node"], e["node_name"]) for e in told("stump_dm")] == [("Gil", K3, "macOS")] and not told("message"), (asked, events))
check("...our answer goes sealed, to their own address", json.loads(api.stump_dm_e2e(K3, "Gil"))["state"] == "locked"
      and mac.direct_person("Gil")["addr"] == gil.addr and nobody(0.2), asked)
gil.write("again", at(gil)); gil.write("and without it")
check("...the next ones too, with it or not", dms(K3, "Gil") == ["I'm at macOS", "again", "and without it"] and nobody(0.2), dms(K3, "Gil"))
quiet(); zoe = Person("Zoé", announced=False); RNS.Identity.remember(None, bytes.fromhex(zoe.addr), zoe.i.get_public_key(), zoe.data)
zoe.write("é" * 90, at(zoe))
check("a name with capitals and accents, as the Stump signed it, even when we didn't keep their announce", dms(K3, "Zoé") == ["é" * 90], (dms(K3, "zoé"), chat(zoe)))
quiet(); max_ = Person("Max"); mac._learn_key("max", max_.i.get_public_key().hex(), max_.addr, "page")
c.store.add_dm(K3, "max", True, "hi max", "delivered"); max_.write("hi!", at(max_))
check("...but the conversation we have keeps its name: not a second one beside it", dms(K3, "max") == ["hi max", "hi!"] and not dms(K3, "Max"), (dms(K3, "max"), dms(K3, "Max")))
quiet(); hugo = Person("hugo"); hugo.write(*cut[0]); hugo.write("that was me", at(hugo))
check("a voice note first, which can't say it: with the text after it, it moves there", wait(lambda: sorted(dms(K3, "hugo")) == sorted(["♪ 1/3", "that was me"]))
      and hugo.addr not in chats(), (dms(K3, "hugo"), chat(hugo)))
check("...told as the Stump's", wait(lambda: told("stump_dm")) and not told("message"), events)
quiet(); lou = Person("lou", announced=False); lou.write("no announce yet", at(lou)); time.sleep(0.2); lou.announce()
check("before their announce: once it's here", wait(lambda: dms(K3, "lou") == ["no announce yet"]) and nobody() and lou.addr not in chats(), (asked, chat(lou)))
check("...told once, as the Stump's", wait(lambda: len(told("stump_dm")) == 1) and not told("message"), events)

fakes = {"signed by someone else": lambda p: at(p, by=RNS.Identity()), "signed for another reader": lambda p: at(p, reader="ab" * 16),
         "signed for another writer": lambda p: at(gil, name=p.nick), "signed for another name": lambda p: at(p, text=f"stump-at:{p.addr}:{c.address}:Gil".encode()),
         "of a Stump we never heard": lambda p: at(p, stump="cd" * 16), "of a peer who isn't a Stump": lambda p: at(p, by=paul.i, stump=paul.addr),
         "that makes no sense": lambda p: {0xFB: "at", 0xFC: ["x", 5]}, "with something else in it": lambda p: {0xFB: "at", 0xFC: 7},
         "with a name on another Stump": lambda p: at(p, name=p.nick + "@Qwerty")}
for i, (why, fields) in enumerate(fakes.items()):
    quiet(); p = Person(f"fake{i}"); p.write("let me in", fields(p))
    check(f"{why}: in Chats, and the Stumps are asked, as without it", wait(lambda: any(asked.values())) and chat(p) == ["let me in"]
          and not dms(K3, p.nick), (asked, chat(p)))
quiet(); ken = Person("ken"); ken.write("not mine", at(ken), signer=RNS.Identity())
check("a message that isn't signed by its writer: nothing of it is taken", not dms(K3, "ken") and mac._held_key("ken") is None and nobody(), (dms(K3, "ken"), asked))

quiet(); gil2 = Person("Gil"); gil2.write("new browser", at(gil2))
check("a name we know, with another key: it waits in Chats for the person, nothing asked", who(gil2)["state"] == "changed" and nobody()
      and chat(gil2) == ["new browser"] and "new browser" not in dms(K3, "Gil") and json.loads(api.stump_dm_e2e(K3, "Gil"))["state"] == "changed", (who(gil2), asked))
api.stump_dm_trust(K3, "Gil", gil2.i.get_public_key().hex())
check("...once it's taken, it's there", dms(K3, "Gil")[-1:] == ["new browser"] and gil2.addr not in chats(), dms(K3, "Gil"))
quiet(); hugo.write("with my new name", at(hugo, name="Hugo2"))
check("someone we know has a new name: the conversation follows", dms(K3, "Hugo2")[-1:] == ["with my new name"] and len(dms(K3, "Hugo2")) == 3
      and not dms(K3, "hugo") and nobody(0.3), (dms(K3, "Hugo2"), dms(K3, "hugo")))
quiet(); ivy = Person("ivy"); ivy.write("who am I"); wait(lambda: asked["LaBuche"]); says(labuche, "ivy@macOS", ivy); ivy.write("it's me", at(ivy))
check("known through another Stump already: it stays one conversation, whichever", wait(lambda: len(dms(K3, "ivy")) + len(dms(K1, "ivy@macOS")) + len(dms(K1, "ivy")) == 2)
      and sorted([len(dms(K3, "ivy")), len(dms(K1, "ivy@macOS")) + len(dms(K1, "ivy"))]) == [0, 2] and ivy.addr not in chats(), (dms(K3, "ivy"), dms(K1, "ivy@macOS"), dms(K1, "ivy"), chat(ivy)))
quiet(); api.stump_block_nick(K3, "Gil"); gil2.write("hey", at(gil2))
check("someone blocked at that Stump: nothing shows", "hey" not in dms(K3, "Gil") and gil2.addr not in chats() and not told("stump_dm"), events)
quiet(); zed = Person("zed"); labuche.on_mesh_content(f"[KEY] zed {zed.addr} page"); zed.write("hi")
check("a [KEY] line nobody asked for says nothing: the Stump is asked", wait(lambda: any(asked.values())) and chat(zed) == ["hi"], (asked, chat(zed)))

c.store.upsert_stump_node(K1, "mesh", "a1" * 16, release="1.0.0-beta.162")
asked["LaBuche"].clear(); c.desk.cancel(K1)
api.stump_ask_people(K1); c.desk.items[(K1, "people")]["sent"] -= 40; api.stump_ask_people(K1)
check("who's here: a second tap while it waits sends nothing", asked["LaBuche"].count("/people") == 1, asked["LaBuche"])
c.desk.items[(K1, "people")]["sent"] -= 60; api.stump_ask_people(K1)
check("...after no answer, it does", asked["LaBuche"].count("/people") == 2, asked["LaBuche"])

print("ALL NEWCOMERS TESTS PASSED" if fails == 0 else f"{fails} NEWCOMERS TEST(S) FAILED")
sys.stdout.flush(); os._exit(1 if fails else 0)

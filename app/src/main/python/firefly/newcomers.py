"""Someone we never wrote with sends a message to our own address: are they at a Stump?

A person in a browser at a Stump has an LXMF address of their own, and writes to us from it. Until
29 Dec that message was filed in Chats, as a peer's, and the Stump's conversation with them stayed
empty (claude/memo-dm-in-chats.md). Now the Stump is asked who has that name (/key over LoRa, its
/rrc/key over Wi-Fi). Only its answer counts, and only when it gives this very address: the name in
an announce is whatever its owner says.

  same address     -> the Stump's conversation, with all that was in Chats from them
  another, or none -> Chats, like anyone
  a key that isn't the one we trust for that name -> Chats until the person takes it (trust_key)

Who is asked about: an address announced as a browser's; or anyone whose name a Stump lists.

Nobody has to be asked when their message says it: from 1.0.0-beta.164 the first one carries, sealed
inside, "alice, at this Stump", signed by that Stump (read_word). It then never shows in Chats.
"""
import threading
import time

import RNS
import LXMF
from LXMF.LXMessage import LXMessage

from . import e2e, stump
from .stump_session import KEY_FROM_BETA, WIFI


class Newcomers:
    ANNOUNCE_S = 45             # their announce, when the message came before it
    ANSWER_S = 120              # one Stump's answer
    NOTICE_S = 30               # a notification doesn't wait longer than this for it
    MAX_STUMPS = 3              # asked about one person
    AGAIN_S = {"no": 3600, "no_answer": 300, "changed": 3600, "stump": 60}      # asked again after
    BURST, EVERY_S = 5, 60      # people asked about: so many at once, then one a minute (airtime)

    def __init__(self, core):
        self.core, self.lock = core, threading.RLock()
        self.asked = stump.Recent()         # address -> {state, at, node, nick, notices, unchecked, word}
        self._tokens, self._refill = float(self.BURST), time.time()

    # ---------------------------------------------------------------- from the engine and the screen
    def wrote(self, peer, notice, msg_id=None, lxm=None):
        """A message of theirs was just filed in Chats. -> True when its notification waits until
        we know who they are. `lxm`: its signature couldn't be checked, their key isn't here yet."""
        with self.lock:
            a = self.asked.get(peer)
            if a is None or a["state"] != "asking":
                if not (lxm or self._worth_asking(peer)) or not self._due(a):
                    return False
                a = self._start(peer)
            if notice:
                a["notices"].append(notice)
            if lxm is not None:
                a["unchecked"].append((msg_id, lxm))
            return True

    def opened(self, peer):
        """Their chat was opened by hand: before anything is written there."""
        self.core.file_known_people(peer)
        with self.lock:
            a = self.asked.get(peer)
            if (a is None or a["state"] == "no_answer" and time.time() - a["at"] > 60) and self._worth_asking(peer):
                self._start(peer)

    def view(self, peer):
        """-> {"state": asking | stump | changed | "", "node", "nick", "stump": its name}."""
        a = self.asked.get(peer) or {}
        state, node, nick = a.get("state") or "", a.get("node"), a.get("nick")
        if state != "asking":
            p = self.core.store.person_at(peer)
            if p and (self.core.in_browser(peer, p) or state == "stump" and not self.core.store.last_message_at(peer)):
                state, node, nick = "stump", p["node"], self.core.nick_of(p, peer)
        if state not in ("asking", "stump", "changed"):
            return {"state": ""}
        return {"state": state, "node": node, "nick": nick,
                "stump": (self.core.store.stump_node(node) or {}).get("name") if node else None}

    def forget(self, peer):
        with self.lock:
            self.asked.pop(peer, None)

    # ---------------------------------------------------------------- said inside the message
    def read_word(self, peer, lxm):
        """Their message (its own signature is good) says "alice, at this Stump", signed by that Stump
        for them and for us: taken at once. -> "stump"; "changed" (we trust another key for that name:
        the person has to take this one); None: nothing said, or nothing we can check."""
        said = e2e.where_from(lxm.fields)
        if said is None:
            return None
        name, h, sig = said
        nodes = [n for n in self.core.store.stump_nodes() if n["key"] == "mesh:" + h or (n.get("lxmf") or "") == h]
        by, writer = RNS.Identity.recall(bytes.fromhex(h)) if nodes else None, RNS.Identity.recall(bytes.fromhex(peer))
        if by is None or writer is None or not by.validate(sig, e2e.at_text(peer, self.core.address, name)):
            return None
        # Its Wi-Fi side when that answers, else its LoRa side: a conversation is the same on both.
        nodes.sort(key=lambda n: (not (n["transport"] == WIFI and n.get("online")), n["transport"] == WIFI))
        key = nodes[0]["key"]
        state = self.core.session(key).take_word(name, writer.get_public_key().hex(), peer)
        with self.lock:
            a = self.asked.get(peer)
            if state and a is not None and a["state"] == "asking":
                a["word"] = (state, key, name)          # (the question on its way doesn't matter any more)
            elif state:
                self.asked[peer] = {"state": state, "at": time.time(), "node": key, "nick": name, "notices": [],
                                    "unchecked": [], "word": None}
        return state

    # ---------------------------------------------------------------- whether, and where to ask
    def _due(self, a):
        return a is None or time.time() - a["at"] >= self.AGAIN_S.get(a["state"], 0)

    def _name(self, peer):
        data = RNS.Identity.recall_app_data(bytes.fromhex(peer))
        name = LXMF.display_name_from_app_data(data) if data else None
        return (name or (self.core.store.peer(peer) or {}).get("name") or "").strip()

    def _worth_asking(self, peer):
        if self.core.store.stump_address(peer):
            return False                        # we know who they are
        if self.core._takes_one_packet(peer):
            return True
        # Someone in an app: only when a Stump lists that name, and we don't already talk in Chats.
        return not self.core.store.has_written_to(peer) and any(
            self._listed(k, self._name(peer)) for k in self._stumps())

    def _stumps(self):
        """One entry of each Stump that can say who someone is now, the last heard first: its
        Wi-Fi side when that answers, else its LoRa side (from beta.159)."""
        out, seen = [], set()
        for n in self.core.store.stump_nodes():
            keys = self.core.same_stump(n["key"])
            if seen & set(keys):
                continue
            seen.update(keys)
            wifi = next((k for k in keys if k.startswith(WIFI + ":") and (self.core.store.stump_node(k) or {}).get("online")), None)
            mesh = next((k for k in keys if k.startswith("mesh:")), None)
            beta = max([stump.release_beta((self.core.store.stump_node(k) or {}).get("release")) or 0 for k in keys])
            if wifi:
                out.append(wifi)
            elif mesh and beta >= KEY_FROM_BETA and self.core.can_reach(mesh[5:]):
                out.append(mesh)
        return out

    def _listed(self, key, name):
        """The nicks under which this Stump lists someone of that name: alice, or alice@Qwerty for
        someone on a neighbour of its."""
        low, out = name.lower(), []
        for k in self.core.same_stump(key) if low else ():
            sess = self.core.sessions.get(k)
            names = list((self.core.store.stump_node(k) or {}).get("users") or [])
            names += [p[0] for p in (sess.who.get("people") or [])] if sess else []
            for n in (stump.bare_nick(x) for x in names if isinstance(x, str)):
                if (n.lower() == low or n.lower().startswith(low + "@")) and n not in out:
                    out.append(n)
        return out

    def _places(self, peer, name):
        """(Stump, nick) to ask, the most likely first: where that name is listed; then, for
        someone in a browser, the Stumps we use, then the others."""
        listed, used, others = [], [], []
        for k in self._stumps():
            names = self._listed(k, name)
            if names:
                listed += [(k, n) for n in names[:2]]
            elif self.core._takes_one_packet(peer):
                # (used: one that has told us our name there; every entry has a room from the start)
                met = any((self.core.store.stump_node(x) or {}).get("nick") for x in self.core.same_stump(k))
                (used if met else others).append((k, name))
        return (listed + used + others)[:self.MAX_STUMPS]

    def _allowed(self):
        with self.lock:
            now = time.time()
            self._tokens = min(self.BURST, self._tokens + (now - self._refill) / self.EVERY_S)
            self._refill = now
            if self._tokens < 1:
                return False
            self._tokens -= 1
            return True

    # ---------------------------------------------------------------- asking
    def _start(self, peer):
        a = self.asked[peer] = {"state": "asking", "at": time.time(), "node": None, "nick": None, "notices": [],
                                "unchecked": [], "word": None}
        threading.Thread(target=self._run, args=(peer, a), daemon=True, name="who-wrote").start()
        t = threading.Timer(self.NOTICE_S, self._tell, args=(a,))
        t.daemon = True
        t.start()
        return a

    def _run(self, peer, a):
        state = "no_answer"
        try:
            if self.core._recall(bytes.fromhex(peer), wait=self.ANNOUNCE_S) is not None:
                forged = not self._check(peer, a)
                state = "no" if forged or a["word"] or not self._worth_asking(peer) else self._ask(peer, a)
                if a["word"]:
                    state, a["node"], a["nick"] = a["word"]
                if state == "stump":
                    self.core.to_stump(peer, a["node"], a["nick"])
        except Exception as e:
            RNS.log(f"asking who {peer[:8]} is failed: {e}", RNS.LOG_WARNING)
        with self.lock:
            a["state"], a["at"] = state, time.time()
        try:
            if self._check(peer, a) and state == "stump":     # one more that came while we asked
                self.core.to_stump(peer, a["node"], a["nick"])
        except Exception as e:
            RNS.log(f"filing what {peer[:8]} wrote failed: {e}", RNS.LOG_WARNING)
        self._tell(a)
        self.core.store.version += 1            # (kept in memory only: the screen is told here)

    def _check(self, peer, a):
        """Messages that came before their writer's key: checked now, and what they say of where they
        come from. -> False when none of them is really theirs."""
        with self.lock:
            waiting, a["unchecked"] = a["unchecked"], []
        good = 0
        for msg_id, lxm in waiting:
            again = LXMessage.unpack_from_bytes(lxm.packed)
            if again.signature_validated:
                self.core.store.set_verified(msg_id)
                self.read_word(peer, again)
                good += 1
        return bool(good) or not waiting

    def _ask(self, peer, a):
        name, answered = self._name(peer), True
        if not name or " " in name:
            return "no"
        for key, nick in self._places(peer, name):
            if a["word"]:
                return "no"                     # (their next message has said it meanwhile)
            if not self._allowed():
                return "no_answer"
            sess = self.core.session(key)
            with self.lock:
                a["node"], a["nick"] = sess.key, nick
            self.core.store.version += 1
            said, addr = sess.who_has(nick, self.ANSWER_S)
            if addr == peer:
                return "changed" if said == "changed" else "stump"
            answered = answered and said != "no_answer"
        with self.lock:
            a["node"] = a["nick"] = None
        return "no" if answered else "no_answer"

    def _tell(self, a):
        """The notifications that waited, as what they turned out to be: one each, once."""
        with self.lock:
            notices, a["notices"] = a["notices"], []
            stump_dm = a["state"] == "stump"
        if stump_dm and self.core.stump_blocks(a["node"], a["nick"]):
            return
        for n in notices:
            if stump_dm:
                n = {"type": "stump_dm", "node": a["node"], "nick": a["nick"], "text": n["text"] or n.get("label") or "",
                     "node_name": (self.core.store.stump_node(a["node"]) or {}).get("name")}
            self.core.emit(n)


def unknown_source(lxm):
    """Its signature couldn't be checked because we don't have its writer's key (yet); a wrong
    signature is another matter."""
    return getattr(lxm, "unverified_reason", None) == LXMessage.SOURCE_UNKNOWN and bool(getattr(lxm, "packed", None))

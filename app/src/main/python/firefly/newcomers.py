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

Nobody has to be asked when the Stump says it by itself, just before someone's first message (from
1.0.0-beta.164, claude/reply-label-stump-people.md): the same answer, unasked. Their message then never
shows in Chats. It can be late or lost, so without it we wait a few seconds, then ask.
"""
import threading
import time

import RNS
import LXMF
from LXMF.LXMessage import LXMessage

from . import e2e, stump
from .stump_session import KEY_FROM_BETA, TELLS_FROM_BETA, WIFI


class Newcomers:
    TOLD_S = 5                  # after a message: the Stump may be saying who it is by itself
    TOLD_KEEP_S = 3600          # ...and it holds for the message that comes this much later
    ANNOUNCE_S = 45             # their announce, when the message came before it
    ANSWER_S = 120              # one Stump's answer
    NOTICE_S = 30               # a notification doesn't wait longer than this for it
    MAX_STUMPS = 3              # asked about one person
    AGAIN_S = {"no": 3600, "no_answer": 300, "changed": 3600, "stump": 60}      # asked again after
    BURST, EVERY_S = 5, 60      # people asked about: so many at once, then one a minute (airtime)

    def __init__(self, core):
        self.core, self.lock = core, threading.RLock()
        self.asked = stump.Recent()         # address -> {state, at, node, nick, notices, unchecked}
        self.tellings = stump.Recent(200)   # address -> {key, nick, where, at, used}: said unasked by a Stump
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
                tells = any((stump.release_beta(n.get("release")) or 0) >= TELLS_FROM_BETA for n in self.core.store.stump_nodes())
                a = self._start(peer, self.TOLD_S if tells else 0)
            if notice:
                a["notices"].append(notice)
            if lxm is not None:
                a["unchecked"].append((msg_id, lxm))
            return True

    def opened(self, peer):
        """Their chat was opened by hand: before anything is written there."""
        self.use_told(peer)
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

    # ---------------------------------------------------------------- said by the Stump, unasked
    def told(self, sess, nick, addr, where):
        """"[KEY] alice <address> page", signed by the Stump, and we hadn't asked: from 1.0.0-beta.164 it
        comes just before someone's first message to us. Kept to file what they write; it opens no
        conversation, and asks nothing of the radio."""
        with self.lock:
            self.tellings[addr] = {"key": sess.key, "nick": nick, "where": where, "at": time.time()}
            waiting = addr in self.asked
        if waiting or self.core.store.stump_address(addr) or self.core.store.last_message_at(addr):
            # Their message came first, or we know them (under another name, maybe). In its own
            # thread: the Stump's session is busy with this line.
            threading.Thread(target=self._told_late, args=(addr,), daemon=True, name="who-wrote").start()

    def _told_late(self, addr):
        try:
            if self.use_told(addr) == "stump":
                t = self.tellings[addr]
                self.core.to_stump(addr, t["key"], t["nick"])
                self.core.store.version += 1
        except Exception as e:
            RNS.log(f"filing what {addr[:8]} wrote failed: {e}", RNS.LOG_WARNING)

    def use_told(self, peer):
        """What a Stump said lately of this address: taken, if it fits their key. -> "stump", "changed"
        (we trust another key for that name: the person has to take this one), or None."""
        t = self.tellings.get(peer)
        if not t or time.time() - t["at"] > self.TOLD_KEEP_S:
            return None
        if t.get("used"):
            return t["used"]
        ident = RNS.Identity.recall(bytes.fromhex(peer))        # (from their announce, which came just before)
        if ident is None:
            return None
        t["used"] = self.core.session(t["key"]).take_told(t["nick"], ident.get_public_key().hex(), peer, t["where"])
        return t["used"]

    def told_of(self, sess, nick):
        """The address a Stump gave us lately for this name there, unasked."""
        keys = self.core.same_stump(sess.key)
        with self.lock:
            return next((addr for addr, t in reversed(list(self.tellings.items()))
                         if t["key"] in keys and t["nick"].lower() == nick.lower()), None)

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
    def _start(self, peer, patience=0):
        """`patience`: how long the Stump may take to say it by itself, before we ask."""
        a = self.asked[peer] = {"state": "asking", "at": time.time(), "node": None, "nick": None, "notices": [],
                                "unchecked": [], "patience": patience}
        threading.Thread(target=self._run, args=(peer, a), daemon=True, name="who-wrote").start()
        t = threading.Timer(self.NOTICE_S, self._tell, args=(a,))
        t.daemon = True
        t.start()
        return a

    def _run(self, peer, a):
        state = "no_answer"
        try:
            if self.core._recall(bytes.fromhex(peer), wait=self.ANNOUNCE_S) is not None:
                forged = not self._check(a)
                state = "no" if forged else self._said_already(peer, a)
                if not state:
                    state = self._ask(peer, a) if self._worth_asking(peer) else "no"
                if state == "stump":
                    self.core.to_stump(peer, a["node"], a["nick"])
        except Exception as e:
            RNS.log(f"asking who {peer[:8]} is failed: {e}", RNS.LOG_WARNING)
        with self.lock:
            a["state"], a["at"] = state, time.time()
        try:
            if self._check(a) and state == "stump":     # one more that came while we asked
                self.core.to_stump(peer, a["node"], a["nick"])
        except Exception as e:
            RNS.log(f"filing what {peer[:8]} wrote failed: {e}", RNS.LOG_WARNING)
        self._tell(a)
        self.core.store.version += 1            # (kept in memory only: the screen is told here)

    def _said_already(self, peer, a):
        """The Stump's own word on it, unasked: waited for a moment."""
        until = a["at"] + a["patience"]
        while True:
            state = self.use_told(peer)
            if state or time.time() >= until:
                break
            time.sleep(0.1)
        if state:
            t = self.tellings[peer]
            with self.lock:
                a["node"], a["nick"] = t["key"], t["nick"]
        return state

    def _check(self, a):
        """Messages that came before their writer's key: checked now. -> False when none of them is
        really theirs."""
        with self.lock:
            waiting, a["unchecked"] = a["unchecked"], []
        good = 0
        for msg_id, lxm in waiting:
            again = LXMessage.unpack_from_bytes(lxm.packed)
            if again.signature_validated:
                self.core.store.set_verified(msg_id)
                good += 1
        return bool(good) or not waiting

    def _ask(self, peer, a):
        name, answered = self._name(peer), True
        if not name or " " in name:
            return "no"
        for key, nick in self._places(peer, name):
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

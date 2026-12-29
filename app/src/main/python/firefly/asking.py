"""What the app asks Stumps over LoRa: one question at a time (claude/design-sync-over-lora.md, part 3).

Who's here, the rooms, the billboard, who someone is: each used to go out by itself, and a second tap
sent it again. On a slow radio that is what made it slow (Rodrigo, 28 Dec). Now each question has one
state, the same for the screen and for the radio:

  idle       never asked
  queued     waits its turn: another question, or a message someone wrote, goes first
  asking     sent, no answer yet
  slow       ...for 20 s
  no_answer  ...for 90 s. An answer that comes later is still taken.
  ok         answered

Asked again while it waits: nothing more is sent.
"""
import threading
import time

import RNS

from . import stump

WAITING = ("queued", "asking", "slow")


class Desk:
    SLOW_S, WAIT_S = 20, 90
    HOLD_S = 45                 # an unanswered question holds up the next one to that Stump for this long
    HOLD_OTHERS_S = 20          # ...and one to another Stump, on the same radio
    WRITING_S = 30              # a message someone wrote goes first, for this long at most
    TICK_S = 0.5

    def __init__(self, core):
        self.core, self.lock = core, threading.RLock()
        self.items = stump.Recent(500)          # (Stump, what) -> {key, what, state, rank, queued, sent, go, tick}
        self.ours = stump.RecentSet(500)        # ids of the messages that carry a question
        self._ticking = False

    # ---------------------------------------------------------------- asking
    def ask(self, key, what, go, now=False, rank=1, tick=None):
        """`go()` sends the question (it takes no session's lock: another's answer may call it). `now`:
        a message waits for the answer, it doesn't queue. `rank`: 0 goes before 1. `tick()`: called
        while it waits. -> False when that question is already waiting."""
        with self.lock:
            q = self.items.get((key, what))
            if q and self._state(q) in WAITING:
                return False
            q = self.items[(key, what)] = {"key": key, "what": what, "state": "queued", "rank": rank,
                                           "queued": time.time(), "sent": 0.0, "go": go, "tick": tick, "said": None}
        if now:
            self.hurry(key, what)
        self.turn()
        self._watch()
        self.core.store.version += 1
        return True

    def hurry(self, key, what):
        """It doesn't wait its turn any more."""
        with self.lock:
            q = self.items.get((key, what))
            if not q or q["state"] != "queued":
                return
            self._sent(q)
        self._go(q)

    def sent_by_hand(self, key, what):
        """The same question, typed as a command: it has gone already."""
        with self.lock:
            self.items[(key, what)] = {"key": key, "what": what, "state": "asked", "rank": 1, "queued": time.time(),
                                       "sent": time.time(), "go": None, "tick": None, "said": None}
        self._watch()

    def again(self, key, what):
        """It was asked once more (the Stump said to): the wait starts over."""
        with self.lock:
            q = self.items.get((key, what))
            if q and q["state"] == "asked":
                q["sent"] = time.time()

    def gave_up(self, key, what):
        """Whoever asked waits no longer. (An answer is still taken.)"""
        with self.lock:
            q = self.items.get((key, what))
            if q and q["state"] == "asked":
                q["sent"] = 0.0
        self.turn()

    def answered(self, key, what):
        with self.lock:
            q = self.items.get((key, what))
            if q is None or q["state"] == "ok":
                return
            q["state"] = "ok"
        self.core.store.version += 1            # (kept in memory only: the screen is told here)
        self.turn()

    def cancel(self, key, what=None):
        """Not wanted any more. Without `what`: everything asked of that Stump."""
        with self.lock:
            for k in [k for k in self.items if k[0] == key and what in (None, k[1])]:
                del self.items[k]
        self.turn()

    # ---------------------------------------------------------------- how it's going
    def view(self, key, what):
        with self.lock:
            q = self.items.get((key, what))
            return self._state(q) if q else "idle"

    def waits(self, key, what):
        return self.view(key, what) in WAITING

    def open(self, key, what):
        """Sent and not answered, however long ago."""
        with self.lock:
            q = self.items.get((key, what))
            return bool(q and q["state"] == "asked")

    def _state(self, q):
        if q["state"] != "asked":
            return q["state"]
        age = time.time() - q["sent"]
        return "asking" if age < self.SLOW_S else "slow" if age < self.WAIT_S else "no_answer"

    # ---------------------------------------------------------------- whose turn it is
    def turn(self):
        """Send what may go now. Called when something is asked or answered, and every half second."""
        while not self.core.someone_writes(self.WRITING_S):
            with self.lock:
                q = self._next()
                if q is None:
                    return
                self._sent(q)
            self._go(q)

    def _next(self):
        queued = sorted((q for q in self.items.values() if q["state"] == "queued"), key=lambda q: (q["rank"], q["queued"]))
        now, out = time.time(), [q for q in self.items.values() if q["state"] == "asked"]
        for q in queued:
            if not any(now - o["sent"] < (self.HOLD_S if o["key"] == q["key"] else self.HOLD_OTHERS_S) for o in out):
                return q
        return None

    @staticmethod
    def _sent(q):
        q["state"], q["sent"] = "asked", time.time()

    def _go(self, q):
        try:
            q["go"]()
        except Exception as e:
            RNS.log(f"{q['what']} couldn't be asked of {q['key']}: {e}", RNS.LOG_WARNING)
            with self.lock:
                q["sent"] = 0.0                 # no answer can come: say so now
        self.core.store.version += 1

    # ---------------------------------------------------------------- the clock
    def _watch(self):
        with self.lock:
            if self._ticking:
                return
            self._ticking = True
        threading.Thread(target=self._clock, daemon=True, name="stump-questions").start()

    def _clock(self):
        while self.core.running:
            time.sleep(self.TICK_S)
            with self.lock:
                waiting = [q for q in self.items.values() if q["state"] == "queued" or self._state(q) in WAITING
                           or q["state"] == "asked" and q["said"] != "no_answer"]
                if not waiting:
                    self._ticking = False
                    return
                turned = False
                for q in waiting:
                    st = self._state(q)
                    turned = turned or st != q["said"]
                    q["said"] = st
            if turned:
                self.core.store.version += 1    # "asking" became "slow", or "no answer"
            for q in waiting:
                if q["tick"] and q["state"] == "asked":
                    try:
                        q["tick"]()
                    except Exception as e:
                        RNS.log(f"{q['what']} of {q['key']}: {e}", RNS.LOG_WARNING)
            self.turn()
        with self.lock:
            self._ticking = False

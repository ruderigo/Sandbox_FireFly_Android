"""A chat session with one Stump node, over the mesh or over Wi-Fi.

CLIENT_QUICKSTART.md: "Treat LoRa/LXMF and WiFi/HTTP as the same protocol
over different pipes, not two different clients." That's this file. A
session owns the node's state (room, rooms, people, your nick, /auth) and
turns every line the node sends into room lines and DM threads in the Store.
Two small pipe classes differ only in how lines travel:

  MeshPipe  LXMF messages to the node's lxmf.delivery address. Replies and
            room traffic come back as LXMF messages, one line per item.
  WifiPipe  POST /rrc/send (replies in the response) and GET /rrc/poll
            (room traffic, incoming DMs), polled at 2 s with backoff+jitter.

DMs follow the quickstart exactly: a DM you send shows as *pending* until the
node's own `[DM] <you>: text` line confirms a recipient was found, or `⊖ nick`
says there's no one by that name.
"""
import hashlib
import json
import re
import queue
import random
import secrets
import threading
import time
import urllib.parse
import urllib.request

import RNS

from . import stump
from . import e2e
from . import greeting
from .asking import WAITING

MESH, WIFI = "mesh", "wifi"
POLL_BASE_S, POLL_MAX_S, POLL_JITTER = 2.0, 30.0, 0.30
MESH_LANDING_ROOM = "lora-mesh"     # was #lxmf before Stump 1.0.0-beta.4; learned from the node's → #room
ECHO_AFTER_S = 4            # over Wi-Fi: how long a line of ours may take to come back in a poll
ECHO_POLLS = 2              # ...and how many polls after that without it mean "the Stump restarted"
HELLO_OK = ("/auth", "/nick", "/help", "/whoami")    # what a Stump takes before the greeting (beta.31)
HELLO_WAIT_S = 25                   # how long a line waits for the greeting before it's "not sent"
GREET_EVERY_S = 20                  # at most one greeting this often, if the Stump keeps asking
BUSY = 503                          # Stump 1.0.0-beta.24: full right now, "Retry-After: 2"
BUSY_RETRY_S = 2
DIRECT_FROM_BETA = 156      # a Stump that carries messages to and from its people's own addresses
KEY_FROM_BETA = 159         # ...and says over LoRa who someone is (/key bob)
SYNC_FROM_BETA = 163        # ...and answers one question for people, rooms and billboard (/sync)
NOT_WHOLE = "not sent whole"
NO_VOICE = "this Stump takes no voice notes over LoRa (its admin's setting)"
KEY_CHANGED = "their key changed. Tap the ⚠ at the top, compare the code, then send again"
VOICE_REQUEST_MAX = 8000    # bytes of sealed pieces in one request, as the Stump's own page sends them
VOICE_SEALED_MAX = 16384    # a whole sealed voice note, at most
BUSY_TRIES = 3
SLOW_WINDOW_S = 60                  # a ⧗ answers something we sent within this
MOVE_WINDOW_S = 60        # a move's own "✓ me" arrives within this; our lines sent this recently can be re-filed
JOIN_WINDOW_S = 120       # how long a reply can still be the answer to our /join
DM_COMMANDS = ("/msg ", "/m ", "/w ")
VOICE_MIN_MS, VOICE_MAX_MS = 600, 15000       # the node's limits for a voice DM
OPUS_REFUSAL_WINDOW_S = 60                      # how long after sending an Opus DM a sentence can be its refusal


def voice_label(mode, data):
    """How the node writes a voice note in a DM line: ♪ 5.0 s. The length comes from
    the note itself: whole Codec 2 frames, or the Ogg pages of an Opus file."""
    from .audio import duration_ms, label
    return label(duration_ms(mode, data) or 0)


def _note_number(data, ts):
    """The number all pieces of a voice note carry: worked out from the note, so that a note taken up
    again later has the same one."""
    return int.from_bytes(hashlib.sha256(bytes(data) + repr(float(ts)).encode()).digest()[:4], "big")


PARTS = ("people", "rooms", "board")        # in the order /sync names them


def mesh_key(node_hex): return f"{MESH}:{node_hex}"
def wifi_key(base): return f"{WIFI}:{normalize_base(base)}"


def normalize_base(base):
    base = (base or "").strip().rstrip("/")
    if base and "://" not in base:
        base = "http://" + base
    return base


# ====================================================================== pipes
class MeshPipe:
    kind = MESH

    def __init__(self, core, node_hex):
        self.core, self.node_hex = core, node_hex
        self.sent_at = 0.0                  # our last message that puts us in a room there (for 5 min)

    @property
    def address(self): return self.node_hex

    def start(self, session): self.session = session
    def stop(self): pass

    def send(self, line, control=False):
        """Returns the LXMF message id, so room lines and DMs can show delivery to the node."""
        if not line.startswith("/key "):    # asking who someone is isn't visiting (Rodrigo, 29 Dec)
            self.sent_at = time.time()
        if control:
            # /auth must stay one packet: empty title, no fields, opportunistic, never propagated.
            if stump_size(line) > stump.SINGLE_PACKET_LIMIT:
                raise ValueError("control line does not fit in one packet")
            return self.core.send(self.node_hex, line, method="opportunistic")
        return self.core.send(self.node_hex, line, method="auto", allow_propagation=False)

    def here(self):
        """Entering: "I'm here", a message with no text (one packet)."""
        self.sent_at = time.time()
        self.core.here(self.node_hex)

    def send_voice(self, nick, mode, data, dm_id=None, ts=None):
        return self.core.send(self.node_hex, f"/msg {nick}", method="auto", allow_propagation=False,
                              audio=(mode, data))


class UrllibHttp:
    """Default HTTP transport (desktop, tests). On Android, Kotlin supplies one
    bound to the Wi-Fi network, so a hotspot without internet still works."""

    def request(self, method, url, headers_json, body, timeout_ms):
        headers = json.loads(headers_json) if headers_json else {}
        req = urllib.request.Request(url, data=bytes(body) if body is not None else None,
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout_ms / 1000.0) as r:
                return _Result(r.status, r.read())
        except urllib.error.HTTPError as e:
            return _Result(e.code, e.read() or b"")
        except Exception as e:
            return _Result(-1, str(e).encode())


    def udpAsk(self, targets_json, port, payload, wait_ms):
        """Send `payload` over UDP to each target and collect answers for wait_ms.
        "broadcast" is 255.255.255.255 (FIREFLY_BROADCAST, comma-separated, overrides
        it: the tests' loopback Stumps). -> JSON [{"from", "data"}]"""
        import os, socket
        targets = []
        for t in json.loads(targets_json or "[]"):
            if t == "broadcast":
                targets += [x.strip() for x in os.environ.get("FIREFLY_BROADCAST", "255.255.255.255").split(",") if x.strip()]
            else:
                targets.append(t)
        out = []
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.bind(("0.0.0.0", 0))
            for t in targets:
                try:
                    s.sendto(bytes(payload), (t, int(port)))
                except OSError:
                    pass
            end = time.time() + wait_ms / 1000.0
            while True:
                left = end - time.time()
                if left <= 0:
                    break
                s.settimeout(left)
                try:
                    data, addr = s.recvfrom(4096)
                except (socket.timeout, OSError):
                    break
                out.append({"from": addr[0], "data": data.decode("utf-8", "replace")})
        finally:
            s.close()
        return json.dumps(out)


class _Result:
    def __init__(self, status, body): self.status, self.body = status, body


class WifiPipe:
    kind = WIFI

    def __init__(self, base, http):
        self.base = normalize_base(base)
        self.http = http
        self.since = 0
        self.rewind = False                 # ask the next poll from 0 (the Stump's numbers started again)
        self.running = False
        self.outq = queue.Queue()
        self.session = None
        self.interval = POLL_BASE_S
        self.wake = threading.Event()

    @property
    def address(self): return self.base

    def start(self, session):
        self.session = session
        self.running = True
        threading.Thread(target=self._poll_loop, daemon=True, name="stump-poll").start()
        threading.Thread(target=self._send_loop, daemon=True, name="stump-send").start()

    def stop(self):
        self.running = False
        self.outq.put(None)
        self.wake.set()

    def send(self, line, control=False):
        if control:
            # /auth, /nick of the greeting: right away, not behind lines that wait for it.
            threading.Thread(target=self._send_one, args=(line,), daemon=True, name="stump-control").start()
        else:
            self.outq.put(line)
        return None

    def send_dm(self, nick, text, dm_id, ts):
        """A private message: sealed just before it leaves, when we have the person's key (in
        pieces for someone on LoRa: one packet each)."""
        self.outq.put(("dm", nick, text, dm_id, ts))
        return None

    def send_voice(self, nick, mode, data, dm_id=None, ts=None):
        """A voice note: sealed on its way out, like a text (_send_sealed_voice)."""
        self.outq.put(("voice", nick, int(mode), bytes(data), dm_id, ts))
        return None

    def fetch_voice(self, dm_id):
        status, body = self._key_call("GET", f"/rrc/voice?id={int(dm_id)}", timeout_ms=15000)
        return body if status == 200 and body else None

    def voice_plan(self, nick):
        """How a sealed voice note goes to `nick` (Stump 1.0.0-beta.158): {"mode", "lora": in pieces},
        {"no": why not} or {"asking": true}. None: an older Stump, which doesn't carry them."""
        status, raw = self._key_call("GET", f"/rrc/voice?for={urllib.parse.quote(nick, safe='')}")
        if status == 404:
            return None
        try:
            d = json.loads(raw.decode("utf-8")) if status == 200 else None
        except ValueError:
            d = None
        if isinstance(d, dict) and (d.get("no") or d.get("asking") or d.get("mode")):
            return d
        return {"no": "couldn't ask the Stump; send it again", "unknown": True}

    key_note = ""       # why the Stump doesn't have our sealing key: shown in the conversation

    def _key_call(self, method, path, body=None, timeout_ms=8000):
        """A /rrc/key request, asked again when the Stump is full (503 "busy"), as its own page does."""
        for i in range(4):
            status, raw = self._call(method, path, body, timeout_ms=timeout_ms)
            if status != BUSY or i == 3:
                return status, raw
            time.sleep(BUSY_RETRY_S)

    def register_key(self, identity):
        """Give the Stump our sealing key, with its proof (E2E memo step 2): GET a challenge,
        sign `stump-key:`+challenge, POST `<pub> <sig>`. -> True once the Stump holds it;
        else False, and `key_note` says which step failed."""
        def failed(step, status, raw):
            self.key_note = f"{step}: " + (net_reason(raw) if status < 0 else f"HTTP {status}")
            RNS.log(f"Stump E2E {self.base}: {self.key_note} {raw[:80]!r}", RNS.LOG_NOTICE)
            return False
        try:
            status, raw = self._key_call("GET", "/rrc/key?me=1")
            challenge = json.loads(raw.decode("utf-8")).get("challenge") if status == 200 else None
            if not challenge:
                return failed("challenge", status, raw)
            body = f"{identity.get_public_key().hex()} {e2e.key_proof(identity, challenge)}".encode("ascii")
            status, raw = self._key_call("POST", "/rrc/key", body)
            if status != 200 or json.loads(raw.decode("utf-8")).get("ok") is not True:
                return failed("key", status, raw)
            self.key_note = ""
            RNS.log(f"Stump E2E {self.base}: sealing key registered", RNS.LOG_NOTICE)
            return True
        except Exception as ex:
            self.key_note = f"error: {ex}"[:120]
            RNS.log(f"Stump E2E {self.base}: {self.key_note}", RNS.LOG_NOTICE)
            return False

    def fetch_key(self, nick):
        """Ask for a person's sealing key when a DM opens (E2E memo step 3), with a fresh nonce so
        the Stump's signed answer can't be replayed. -> (n_hex, answer dict) on 200/404, else (None, None).
        The answer has nick/pub/addr/sig on 200; {} or {asking:true} on 404 (no key yet)."""
        n = secrets.token_hex(16)
        try:
            q = f"/rrc/key?nick={urllib.parse.quote(nick, safe='')}&n={n}"
            status, raw = self._key_call("GET", q)
            if status in (200, 404):
                try:
                    return n, (json.loads(raw.decode("utf-8")) if raw[:1] == b"{" else {})
                except Exception:
                    return n, {}
            return None, None
        except Exception as ex:
            RNS.log(f"Stump key fetch {self.base} failed: {ex}", RNS.LOG_DEBUG)
            return None, None

    def poke(self):
        self.wake.set()

    # ---------------------------------------------------------------- http
    def _call(self, method, path, body=None, timeout_ms=8000, content_type="text/plain; charset=utf-8"):
        headers = {}
        if body is not None:
            headers = {"Content-Type": content_type, "Content-Length": str(len(body))}
        r = self.http.request(method, self.base + path, json.dumps(headers), body, timeout_ms)
        status = int(_attr(r, "status"))
        raw = _attr(r, "body")
        return status, bytes(raw) if raw is not None else b""

    def _send_loop(self):
        while self.running:
            line = self.outq.get()
            if line is None:
                break
            self._send_one(line)

    def _send_one(self, line):
        item = line                             # as queued: resent as is if the Stump moved
        dm_id = sealed = None
        kept = {}                               # message ids the Stump gave our pieces -> still waiting there?
        ready = []
        if isinstance(line, tuple) and line[0] == "dm":     # ("dm", nick, text, dm_id, ts[, already sealed])
            _, nick, text, dm_id, ts, *ready = line
            line = f"/msg {nick} {text}"        # (what our own bookkeeping goes by; sealed below)
            path, body_bytes, ctype = "/rrc/send", line.encode("utf-8"), "text/plain; charset=utf-8"
        elif isinstance(line, tuple):           # ("voice", nick, mode, frames, dm_id, ts)
            _, nick, mode, data, voice_id, ts = line
            line = f"/msg {nick} {voice_label(mode, data)}"
            path = f"/rrc/voice?to={urllib.parse.quote(nick, safe='')}&mode={mode}"
            body_bytes, ctype = data, "application/octet-stream"
        else:
            path, body_bytes, ctype = "/rrc/send", line.encode("utf-8"), "text/plain; charset=utf-8"
        greeting_line = isinstance(item, str) and item.strip().lower().split(" ", 1)[0] in HELLO_OK
        if not greeting_line and self.session and not self.session.wait_hello():
            self.session.on_http_error("not sent: FireFly couldn't introduce itself to this Stump (/auth, /nick)",
                                       sent=line, unsent=True)
            return
        if isinstance(item, tuple) and item[0] == "voice" and voice_id is not None \
                and self._send_sealed_voice(item, line):
            self.wake.set()
            return
        if dm_id is not None:
            try:
                pieces, refused = (ready[0], None) if ready else self.session.seal_dm(nick, text, ts)
            except Exception as ex:
                pieces, refused = None, f"couldn't be sealed ({ex})"[:160]
            if refused:                         # never sent unsealed instead
                self.session.dm_failed(dm_id, f"not sent: {refused}")
                return
            if pieces:                          # if the Stump moved: the same sealed bytes there
                item = ("dm", nick, text, dm_id, ts, pieces)
            for i, (sealed, copy) in enumerate(pieces or []):
                # The second line: our own copy, which the Stump keeps.
                body_bytes = f"/msg {nick} {sealed}\n{copy}".encode("utf-8")
                if i < len(pieces) - 1:         # (the last one goes the usual way, below)
                    why = self._send_piece(path, body_bytes, sealed, kept)
                    if why:
                        self.session.dm_not_sent(dm_id, NOT_WHOLE if i else "not sent", why)
                        return
        asked, unsure = time.time(), False
        try:
            if sealed:
                status, body, unsure = self._post_sealed(path, body_bytes, content_type=ctype)
            else:
                status, body = self._call("POST", path, body_bytes, content_type=ctype)
            if status == 200 and not greeting_line and b'"hello_required"' in body:
                # The Stump wants the greeting first (a new session): greet, then send it again.
                self.session.hello_needed()
                if self.session.wait_hello():
                    status, body = self._call("POST", path, body_bytes, content_type=ctype)
            for _ in range(BUSY_TRIES):             # 503 busy: the Stump is full right now
                if status != BUSY or not self.running:
                    break
                time.sleep(BUSY_RETRY_S)
                status, body = self._call("POST", path, body_bytes, content_type=ctype)
            if status == 200:
                data = json.loads(body.decode("utf-8") or "{}") if body else {}
                if data.get("error") == "hello_required":
                    self.session.on_http_error("not sent: this Stump wants FireFly to introduce itself first; "
                                               "tap Verify me, then send again", sent=line, unsent=True)
                else:
                    replies = data.get("replies") or []
                    self.session.on_boot(data.get("boot"))
                    if sealed:                  # it confirms with the sealed text: that's this message
                        left = [r for r in replies if not str(r).endswith(sealed)]
                        no = next((str(r) for r in left if str(r).startswith("✗")), None)
                        if len(left) < len(replies):
                            if data.get("sent_id"):
                                kept[data["sent_id"]] = bool(data.get("held"))
                            self.session.dm_sent(dm_id, kept, asked)
                        elif no:                # refused, with its reason
                            self.session.dm_failed(dm_id, no.lstrip("✗ "))
                            left.remove(no)
                        replies = left
                    self.session.on_http_replies(replies, data.get("room"), sent=line,
                                                 hello=data.get("hello"))
            elif status == 404:
                self.session.on_http_error("chat is not offered on this node")
            elif status == 413:
                self.session.on_http_error("message too large for the node (8 KB max)")
            elif status == BUSY:
                self.session.on_http_error("not sent: the Stump is busy (too many connections); tap to send again",
                                           sent=line, unsent=True)
            elif status < 0:
                self._no_answer(item, line, dm_id, body, unsure)
            else:
                self.session.on_http_error(f"send failed (HTTP {status})", sent=line, unsent=True)
        except Exception as e:
            self._no_answer(item, line, dm_id, str(e), unsure)
        self.wake.set()                 # see our line / its effects on the next poll, now

    NO_ANSWER_AGAIN_S = (1, 3)

    def _post_sealed(self, path, body, **how):
        """A sealed text whose answer is lost may be at its reader already: posted again, the very
        same bytes, so the page and the apps show it once. -> (status, body, may one of the tries
        have arrived?)."""
        status, raw = self._call("POST", path, body, **how)
        unsure = status < 0 and isinstance(why_not(raw), Unsure)
        for wait in self.NO_ANSWER_AGAIN_S if unsure else ():
            time.sleep(wait)
            if not self.running:
                break
            status, raw = self._call("POST", path, body, **how)
            if status >= 0:
                break
        return status, raw, unsure

    def _no_answer(self, item, line, dm_id, body, unsure=False):
        """Nothing answered. If the Stump isn't somewhere else now: say so, on the message itself
        when it's a private one. "Not sent" only when that's certain (28 Dec)."""
        if self._resend_elsewhere(item, line):
            return
        why = Unsure(net_reason(body)) if unsure else why_not(body)
        if dm_id is not None:
            self.session.dm_not_sent(dm_id, "not sent", why)
        else:
            self.session.on_http_error(f"not sent: {why}", sent=line, unsent=True)

    def _post_json(self, path, body, sealed_text=False, **how):
        """A POST, asked again while the Stump is full. -> (its answer, None) or (None, why not)."""
        unsure = False
        for _ in range(BUSY_TRIES):
            if sealed_text:
                status, raw, unsure = self._post_sealed(path, body, **how)
            else:
                status, raw = self._call("POST", path, body, **how)
            if status != BUSY:
                break
            time.sleep(BUSY_RETRY_S)
        if status < 0:
            return None, Unsure(net_reason(raw)) if unsure else why_not(raw)
        if status != 200:
            return None, f"HTTP {status}"
        return json.loads(raw.decode("utf-8") or "{}"), None

    def _send_sealed_voice(self, item, line):
        """A voice note, sealed (Stump 1.0.0-beta.158): whole, or in pieces for someone on LoRa, then
        our own copy, which says whether it waits for its reader. -> False when it goes as it is:
        no key for them, or an older Stump (the conversation, and the note, say so)."""
        _, nick, mode, data, dm_id, ts = item
        how = dict(content_type="application/octet-stream", timeout_ms=15000)
        try:
            plan, refused = self.session.seal_voice(nick, mode, data, ts)
            if refused:
                self.session.dm_failed(dm_id, f"not sent: {refused}")
                return True
            if plan is None:
                return False
            self.session.voice_sealed(dm_id)
            asked, kept, more = time.time(), {}, []
            q = f"/rrc/voice?to={urllib.parse.quote(nick, safe='')}&ms={plan['ms']}&sealed="
            for part, body in enumerate(plan["bodies"]):
                answer, why = self._post_json(q + (f"p&part={part}" if plan["pieces"] else "1"), body, **how)
                if why:
                    if part == 0 and self._resend_elsewhere(item, line):
                        return True
                    # (not posted again by itself: the Stump takes one voice note every 5 s)
                    self.session.dm_not_sent(dm_id, "not sent", why)
                    return True
                replies = [str(r) for r in answer.get("replies") or []]
                if not any(r.startswith("[DM] <") for r in replies):
                    self.session.voice_refused(dm_id, nick, replies)
                    return True
                more += [r for r in replies if not r.startswith("[DM] <")]
            answer, _ = self._post_json(f"/rrc/voice?sealed=me&ms={plan['ms']}", plan["copy"], **how)
            if answer and answer.get("sent_id"):
                kept[answer["sent_id"]] = bool(answer.get("held"))
            self.session.dm_sent(dm_id, kept, asked)
            if more:                            # (the Stump's radio is down: it says when it goes)
                self.session.on_http_replies(more, None, sent=line)
        except Exception as ex:
            self.session.dm_failed(dm_id, f"couldn't be sealed ({ex})"[:160])       # never unsealed instead
        return True

    def _send_piece(self, path, body, sealed, kept):
        """One piece of a long sealed message, before the last. -> None once the Stump took it, or why not."""
        data, why = self._post_json(path, body, sealed_text=True)
        if why:
            return why
        replies = [str(r) for r in data.get("replies") or []]
        if not any(r.endswith(sealed) for r in replies):
            return (replies[0].lstrip("✗ ") if replies else "the Stump didn't take it")[:200]
        if data.get("sent_id"):
            kept[data["sent_id"]] = bool(data.get("held"))
        return None

    def hello(self, identity, name, prefer, known_lxmf=None):
        """/hello (Stump 1.0.0-beta.32): both sides prove who they are, in one exchange.
        -> (outcome, answer): "done", "name" (done, but the name is someone else's),
        "refused" (403), "forged" (the Stump's signature doesn't check out), "older" (it greets as an
        older version does, and it didn't before), "other" (another Stump), "unsupported" (an older
        Stump, or one without identities: use /auth + /nick), "unreachable"."""
        store = self.session.store
        code = None                             # our own code in the question: a new one each time

        def call(method, body=None):
            nonlocal code
            for _ in range(4):
                if body is None:
                    code, path = greeting.question()
                    status, raw = self._call(method, path, timeout_ms=8000)
                else:
                    status, raw = self._call(method, "/hello", body, timeout_ms=8000, content_type="application/json")
                if status == 429 or (status == BUSY and raw.strip() == b"busy"):
                    try:
                        wait = float(json.loads(raw.decode("utf-8")).get("retry_after") or 2)
                    except Exception:
                        wait = BUSY_RETRY_S
                    time.sleep(min(max(wait, 0.5), 10))
                    continue
                return status, raw
            return status, raw

        status, raw = call("GET")
        if status < 0:
            return "unreachable", None
        try:
            d = json.loads(raw.decode("utf-8")) if raw[:1] == b"{" else None
        except Exception:
            d = None
        if status != 200 or not isinstance(d, dict) or not d.get("nonce"):
            if store.greets_with_code(known_lxmf):      # it has /hello: a busy moment, or not that Stump
                return ("older" if status == 200 else "unreachable"), None
            return "unsupported", d
        how, lx, nonce = greeting.read(d, code)
        if how == greeting.BAD:
            return "forged", d
        if how != greeting.OWN and (store.greets_with_code(lx) or store.greets_with_code(known_lxmf)):
            return "older", d
        if how == greeting.NONE and known_lxmf:
            return "forged", d                  # a Stump we know always signs
        if how == greeting.OWN:
            store.set_greets_with_code(lx)
        if known_lxmf and lx != known_lxmf.lower():
            return "other", d                   # a real Stump, but another one: the router moved them
        body = json.dumps({**greeting.answer(identity, how, nonce, lx), "name": name, "prefer": prefer}).encode("utf-8")
        status, raw = call("POST", body)
        try:
            a = json.loads(raw.decode("utf-8")) if raw[:1] == b"{" else {}
        except Exception:
            a = {}
        a["stump_pub"] = d.get("pub")           # the Stump's key (verified above): checks signed /rrc/key answers
        if status == 200 and a.get("hello") == "done":
            return ("name" if a.get("error") == "name" else "done"), a
        if status == 403:
            return "refused", a
        if status < 0:
            return "unreachable", a
        return "unsupported", a

    def _resend_elsewhere(self, item, line):
        """Nothing answered: maybe the router gave the Stump a new address. Find it by
        its identity and send this there. A /auth isn't carried over (its challenge
        belongs to this session): Verify again over there."""
        moved = self.session.relocate() if self.session else None
        if moved is None:
            return False
        if isinstance(line, str) and line.lower().startswith(("/auth", "/nick")):
            return True                     # the greeting: the session at the new address greets by itself
        moved.pipe.outq.put(item)
        moved.pipe.poke()
        return True

    def _poll_loop(self):
        while self.running:
            ok = False
            try:
                room = urllib.parse.quote(self.session.room or "main", safe="")
                asked = time.time()
                status, body = self._call("GET", f"/rrc/poll?room={room}&since={self.since}", timeout_ms=10000)
                if status == 200:
                    data = json.loads(body.decode("utf-8"))
                    ids = [m.get("id", 0) for m in (data.get("messages") or []) + (data.get("dms") or [])]
                    self.session.on_http_poll(data, asked)
                    if self.rewind:
                        # The Stump restarted: its messages are numbered from 1 again, below
                        # the number we were asking after (Nov 30: nothing showed until they
                        # caught up). From 0; what we already have isn't shown twice.
                        self.rewind, self.since = False, 0
                    elif ids:
                        self.since = max(self.since, max(ids))
                    ok = True
                elif status == 404:
                    self.session.on_http_error("chat is not offered on this node")
                elif status == BUSY:
                    ok = None                           # full right now (Retry-After: 2): ask again soon
                elif status < 0:
                    self.session.set_online(False, net_reason(body))
                    if self.session.relocate():         # found at a new address: this pipe is done
                        break
                else:
                    self.session.set_online(False, f"HTTP {status}: not a Stump's chat")
            except Exception as e:
                RNS.log(f"Stump poll {self.base} failed: {e}", RNS.LOG_DEBUG)
                self.session.set_online(False, net_reason(str(e)))
                if self.session.relocate():
                    break
            # Reference cadence: 2 s, doubled per failure up to 30 s, reset on success, +0..30% jitter.
            self.interval = (POLL_BASE_S if ok else BUSY_RETRY_S if ok is None
                             else min(self.interval * 2, POLL_MAX_S))
            self.wake.wait(self.interval * (1 + random.random() * POLL_JITTER))
            self.wake.clear()


def net_reason(body):
    """Why a request got no HTTP answer at all (WifiHttp gives status -1 and the
    exception's text), in words: refused, timed out, nothing at that address."""
    t = (bytes(body).decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body or "")).strip()
    low = t.lower()
    if "answer is too long" in low:             # WifiHttp, Bounded.kt
        return "the answer is too long: not read"
    if "refused" in low:
        return "connection refused: nothing is listening at that address"
    if "ehostunreach" in low or "no route to host" in low:
        return "no device at that address on this Wi-Fi"
    if "enetunreach" in low or "network is unreachable" in low:
        return "this Wi-Fi can't reach that address"
    if "timed out" in low or "timeout" in low or re.search(r"after \d+ ?ms", low):
        return "no answer (timed out)"
    if "unable to resolve host" in low or "no address associated" in low:
        return "can't find that name"
    if "cleartext" in low:
        return "plain HTTP refused by the phone"
    return t[:140] or "no answer"


class Unsure(str):
    """Why a request failed, when it may have reached the Stump all the same: only its answer is
    missing (a read that timed out, a connection cut)."""


_NEVER_LEFT = re.compile(r"refused|hostunreach|netunreach|no route to host|unreachable|unable to resolve|"
                         r"no address associated|name or service|cleartext|failed to connect|urlopen error timed out")


def why_not(body):
    """net_reason, as an Unsure unless the request certainly never arrived."""
    t = bytes(body).decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body or "")
    return net_reason(body) if _NEVER_LEFT.search(t.lower()) else Unsure(net_reason(body))


def _attr(obj, name):
    """Kotlin objects expose @JvmField fields; Python doubles expose attributes."""
    v = getattr(obj, name, None)
    if v is None and hasattr(obj, "get" + name.capitalize()):
        v = getattr(obj, "get" + name.capitalize())()
    return v


def _is_hash(v):
    return isinstance(v, str) and len(v) == 32 and all(c in "0123456789abcdefABCDEF" for c in v)


def stump_size(line):
    from .core import single_packet_size
    return single_packet_size(line)


# ====================================================================== session
def _while_open(handler):
    """Run a handler for what the node sent only while the session is open, under its lock."""
    import functools

    @functools.wraps(handler)
    def run(self, *args, **kwargs):
        with self.lock:
            if self.closed:
                return None
            return handler(self, *args, **kwargs)
    return run


class StumpSession:
    def __init__(self, core, pipe, name=None, carry=None):
        self.core = core
        self.store = core.store
        self.pipe = pipe
        self.key = f"{pipe.kind}:{pipe.address}"
        self.lock = threading.RLock()
        node = self.store.stump_node(self.key) or {}
        # Where mesh users land by default is #lora-mesh (#lxmf on older nodes); walk-up Wi-Fi
        # visitors share #main. The node's own replies correct this either way.
        self.room = node.get("room") or (MESH_LANDING_ROOM if pipe.kind == MESH else "main")
        self.nick = node.get("nick")
        self.auth = None
        self.landing = MESH_LANDING_ROOM if pipe.kind == MESH else "main"
        self.voice_sent_at = {}             # pending voice DM id -> when sent
        self.batch_room = None              # the room named in the title of the batch being read
        self.last_move_at = 0.0             # when the node last told us "→ #room"
        self.move_join_pending = False      # that move's own "✓ me" hasn't arrived yet
        self.join_target, self.join_at = None, 0.0
        self.rooms_asked_at = 0.0           # /rooms sent, its answer not in yet (for "refreshing…")
        self.seen_remote = set()            # HTTP messages already stored: (id, time, name, text), see _seen
        self._seen_sealed = set()           # message hashes of sealed DMs already shown (a repeat shows once)
        self.echo_wait = None               # over Wi-Fi: our line the poll hasn't handed back yet
        if carry:                           # the same Stump at a new address: what we already have
            self.seen_remote |= set(carry.get("seen") or ())
            if hasattr(pipe, "since"):
                pipe.since = max(pipe.since, int(carry.get("since") or 0))
        self.closed = False                 # set by stop(): late results are dropped
        self.last_command_at = 0.0          # our last /command or !plugin line (⧗ can answer either)
        self.last_sent = None               # the last thing we sent: {"kind", "id", "text", "at"} (what a ⧗ refused)
        self._reply_to = None               # the line an HTTP reply answers, while it's handled
        self.auto_auth_tried = pipe.kind != WIFI       # Wi-Fi: /auth once connected (Stump 1.0.0-beta.25)
        # The greeting (Stump 1.0.0-beta.31): an app without cookies says who it is before it
        # chats, /auth then /nick <its name>. None: the Stump doesn't ask; "required"; "done".
        # Over Wi-Fi it's "unknown" until the first answer says (lines wait for it, briefly).
        self.hello = "unknown" if pipe.kind == WIFI else None
        self.hello_ok = threading.Event()
        if self.hello is None:
            self.hello_ok.set()
        self.greeted_at = 0.0
        self.greeting_nick = None           # the /nick line we sent as part of the greeting
        self.hello_v2 = False               # this Stump speaks /hello (beta.32)
        self.stump_pub = None               # the Stump's public key (from /hello): checks signed /rrc/key answers
        self.e2e_registered = False         # our sealing key is registered with this Stump (E2E over Wi-Fi)
        # Everyone on the Stump with their room ("people"): each Wi-Fi poll, or asked for over LoRa.
        self.who = {"at": 0.0, "people": [], "all": False, "more": 0}
        self.who_line = None                # how we asked: /people, or /names on a Stump without it
        self.key_asked = {}                 # nick (lower) -> what we asked with /key over LoRa (ask_key)
        self.no_people_cmd = None           # the release of a Stump that didn't know /people
        self.boot = None                    # the Stump's current run (its poll, from 1.0.0-beta.155)
        self._held_dms = {}                 # our DMs it keeps for their reader: id here -> (its ids, since)
        self._e2e_registering = False       # a registration attempt is in flight (don't pile up threads)
        self._e2e_misses = 0                # failed attempts in a row, and when the next may start
        self._e2e_next_try = 0.0
        # The billboard over LoRa (Stump 1.0.0-beta.38): asked with /board, read from its answer.
        self.board_lora = {"state": "idle", "q": "", "posts": [], "items": {}, "at": 0.0, "hash": None,
                           "item": None, "post": {"state": "idle"}}
        # What it last told us over LoRa, with the Stump's hash of each: people, rooms, board (how many
        # notices, the newest); shown at once, and what /sync compares.
        self.parts = {p: {"hash": None, "at": 0.0, "data": None} for p in PARTS}
        self.sync_now, self.sync_got = {}, set()    # the running /sync: each part's hash there now; what came
        self.sync_half, self.sync_tries = 0.0, 0    # when to ask for the other half; how often we did
        self.sync_announced, self.sync_sent_at = False, 0.0
        self.no_sync_cmd = None                     # the release of a Stump that didn't know /sync
        self.synced_at = self.heard_us_at = 0.0     # its last [SYNC]; its last word to us (it has our key and route)
        if pipe.kind == MESH:
            self._load_parts()
        # What we asked and haven't had an answer to: answers over LoRa can come late and in
        # any order, so each is recognised by its shape, not by being the last thing asked.
        self.board_asked = {"list": None, "items": {}, "post": None}     # (arg, when) / {id: when}
        self.bots = set()                   # nicks whose lines are a bot's ("bot": true, beta.36): no DMs to them
        self.auth_quiet, self.auth_before = False, None
        # Who's in the room, in full (Nov 13): a Wi-Fi poll's "users" are this Stump's people
        # only; /names adds the ones on other Stumps (#lora-mesh, nick@stump). FireFly asks
        # /names on entering a room (shown), again every minute over Wi-Fi (quietly), keeps the
        # answer per room, and merges it with each poll's list instead of being overwritten.
        self.names = {}                 # room -> [bare nicks] from its last /names
        self.names_asked = None         # the room /names was last asked in, and when
        self.names_asked_at = 0.0
        self.names_quiet = set()        # rooms whose next /names answer isn't shown
        self.local_users = []           # the last Wi-Fi poll's people (this Stump's only)
        self.here_room = None           # entering over LoRa: the room our /names should find us in
        self.here_at = 0.0              # when that /names went
        self.entered_at = 0.0           # entering over Wi-Fi after a while: when (the poll's answer settles the room)
        self.polled_at = 0.0            # the last poll answer
        self.opening_at, self.opening_ready = 0.0, False    # entering over Wi-Fi: since when; has it finished starting
        # Entering a Stump waits for this (the "verifying…" popup): FireFly proves who it is to
        # every Stump, over Wi-Fi (/hello or /auth) and LoRa (/auth), before the room opens.
        # "idle", "verifying", "ok", "not_needed" (a Stump without /auth), "failed" (+ detail).
        # This run only: a Stump forgets the link after a reboot, so each run proves it again.
        self.verify = {"state": "idle", "detail": "", "at": 0.0}
        self.folded = set()                 # "renamed" pairs already applied
        self.offline_reason = None          # why the last Wi-Fi poll got nothing ("connection refused"…)
        self.hw = None                      # the node's radio state from the poll (Stump 1.0.0-beta.5+)
        # Opening a session isn't hearing the Stump (Nov 9): over LoRa, "seen" comes from its own
        # announces and beacons only; over Wi-Fi, from its answers (set_online).
        self._save(name=name or node.get("name") or pipe.address, room=self.room, active=1,
                   **({"last_seen": time.time()} if pipe.kind == WIFI and not node else {}))
        pipe.start(self)
        if pipe.kind == WIFI:
            self.greet()                    # say who we are first (Stump 1.0.0-beta.31; harmless before)

    @property
    def transport(self): return self.pipe.kind

    def stop(self):
        """After this, nothing from the node is stored any more: a poll or a reply still
        in flight when the Stump is hidden or removed must not write it back."""
        self.pipe.stop()
        self.core.desk.cancel(self.key)
        with self.lock:
            self._save(online=0)
            self.closed = True

    def _save(self, **fields):
        self.store.upsert_stump_node(self.key, self.pipe.kind, self.pipe.address, **fields)

    def relocate(self):
        """Not answering at its address: the session of the same Stump at its new one, or None."""
        if self.pipe.kind != WIFI:
            return None
        if self.closed:
            # Already followed to its new address (by another line that failed first): the
            # lines still in flight here go there too.
            moved = self.core.resolve(self.key)
            return self.core.sessions.get(moved) if moved != self.key else None
        try:
            return self.core.relocate(self.key)
        except Exception as e:
            RNS.log(f"Stump relocate {self.key} failed: {e}", RNS.LOG_WARNING)
            return None

    def set_online(self, online, reason=None):
        self.offline_reason = None if online else reason
        if not online and getattr(self, "hello", None) == "unknown":
            self._hello_not_asked()         # unreachable: lines fail with the real reason, not after a wait
        self._save(online=1 if online else 0, **({"last_seen": time.time()} if online else {}))

    # ------------------------------------------------------------ outgoing
    def post(self, text):
        """Anything typed in the room box: plain text to the room, or a /command."""
        text = text.strip()
        if not text:
            return
        low = text.lower()
        if low.startswith(DM_COMMANDS):
            parts = text.split(" ", 2)
            if len(parts) == 3 and parts[1].strip():
                return self.send_dm(parts[1].lstrip("~"), parts[2])
        if low == "/auth":
            return self.start_auth()
        self._note_join(text)
        if self.pipe.kind == MESH:
            self.core.wrote()
        if text.startswith(("/", "!")):
            self.last_command_at = time.time()
            self.last_sent = {"kind": "command", "id": None, "text": text, "at": time.time()}
        else:
            self.last_sent = {"kind": "line", "id": None, "text": text, "at": time.time(), "room": self.room}
        if self.pipe.kind == WIFI and not text.startswith(("/", "!")):
            self.echo_wait = {"text": text, "at": time.time(), "polls": 0}
        msg_id = self.pipe.send(text)
        if self.pipe.kind == MESH and not text.startswith("/"):
            # Over LXMF your own room lines are never echoed back: draw it now,
            # with the LXMF delivery state of the message that carries it.
            line_id = self.store.add_line(self.key, self.room, "msg", text, nick=self.my_nick(), mine=True, msg_id=msg_id)
            if self.last_sent["kind"] == "line":
                self.last_sent["id"] = line_id
        elif text.startswith("/"):
            self.store.add_line(self.key, self.room, "command", text, nick=self.my_nick(), mine=True,
                                msg_id=msg_id)

    def join(self, room):
        room = room.strip().lstrip("#")
        if room:
            self._note_join(f"/join {room}")
            if self.pipe.kind == MESH:
                self.core.wrote()
            self.pipe.send(f"/join {room}")

    def busy_state(self):
        """For the room's buttons: {"joining": the room a /join is on its way to, or None,
        "refreshing": a /rooms not answered yet}. Over LoRa answers take longer."""
        now = time.time()
        wait = 90 if self.pipe.kind == MESH else 10
        joining = None
        if self.join_target and now - self.join_at < min(JOIN_WINDOW_S, wait) and \
                not stump.same_room(self.join_target, self.room or ""):
            joining = self.join_target
        refreshing = self.part_state("rooms") in WAITING if self.pipe.kind == MESH else \
            bool(self.rooms_asked_at and now - self.rooms_asked_at < wait)
        return {"joining": joining, "refreshing": refreshing, "checking_room": self.checking_room()}

    def _note_join(self, line):
        parts = line.split()
        if parts and parts[0].lower() in ("/join", "/j") and len(parts) > 1:
            self.join_target, self.join_at = parts[1].lstrip("#").lower(), time.time()

    def _joined_by_us(self, room):
        """Is this room the answer to a /join of ours (typed, a button, the switch)?"""
        return bool(self.join_target and stump.same_room(self.join_target, room)
                    and time.time() - self.join_at < JOIN_WINDOW_S)

    def _set_room(self, room, why=None, ours=None):
        """Move our idea of the room, filing any of our own lines that were sent
        in the last moments (to the room we wrongly believed in) where they landed."""
        room = room.lstrip("#")
        if room == self.room:
            return
        if self.room and stump.same_room(room, self.room):
            # The same room under its new name (#lxmf -> #lora-mesh): its history follows.
            self.store.rename_room(self.key, self.room, room)
            if stump.same_room(self.landing, room):
                self.landing = room
            self.room = room
            self._save(room=room)
            return
        old, self.room = self.room, room
        self._save(room=room)
        # Our own /join (typed, a room button, the switch): what we said before leaving stays
        # where we said it. Only a move the Stump makes by itself (#lora-mesh with no radio,
        # put back after a quiet spell) re-files the lines of the last moments. (Nov 17: each
        # room change carried the last minute of our lines along: all of them in one room.)
        if ours is None:
            ours = self._joined_by_us(room)
        if old and not ours:
            self.store.move_recent_own_lines(self.key, old, room, time.time() - MOVE_WINDOW_S)
        if why:
            self.store.add_line(self.key, room, "system", why)
        self._names_for_room()

    NAMES_REFRESH_S = 60                # over Wi-Fi, who's in the room is asked again every minute

    def _room_people(self, users):
        """This Stump's people (a poll's "users", or what's saved) with the ones on other Stumps
        from the room's last /names: everyone, without duplicates, here first."""
        out, seen = [], set()
        for n in list(users) + list(self.names.get((self.room or "").lstrip("#"), [])):
            b = stump.bare_nick(n)
            if b and b not in seen:
                seen.add(b)
                out.append(b)
        return out

    def _names_for_room(self):
        """Entering a room over Wi-Fi: /names at once (its answer shown), so the list is full
        straight away, people on other Stumps included; again every minute, quietly. Over LoRa:
        never by itself (each is a message, its proof and an answer on the radio)."""
        room = (self.room or "").lstrip("#")
        if not room or self.hello == "required":
            return
        if self.pipe.kind != WIFI:
            return          # over LoRa the list is asked by hand (the refresh button): just in time
        now = time.time()
        if self.names_asked != room:
            self.names_asked, self.names_asked_at = room, now
            self.names_quiet.discard(room)
            self.pipe.send("/names")
        elif self.pipe.kind == WIFI and now - self.names_asked_at >= self.NAMES_REFRESH_S:
            self.names_asked_at = now
            self.names_quiet.add(room)
            self.pipe.send("/names")

    # ---------------------------------------------------------------- what we ask over LoRa (asking.py)
    def _load_parts(self):
        """What this Stump last said, from before: shown at once, with its time."""
        kept = self.store.parts(self.key)
        for p in PARTS:
            if p in kept:
                self.parts[p] = kept[p]
        if self.parts["people"]["data"]:
            self.who = dict(self.parts["people"]["data"], at=self.parts["people"]["at"])
        if "notices" in kept:
            n = kept["notices"]
            self.board_lora.update(state="ok" if n["data"] else "empty", posts=n["data"], at=n["at"], hash=n["hash"])

    def _keep_part(self, part, data, hash=None, at=None):
        self.parts[part] = {"hash": hash, "at": at or time.time(), "data": data}
        self.store.keep_part(self.key, part, hash, self.parts[part]["at"], data)

    def _part_in(self, part):
        """This part just came, however it was asked."""
        self.sync_got.add(part)
        self.core.desk.answered(self.key, part)

    def part_state(self, part):
        """idle | queued | asking | slow | no_answer | ok, for people, rooms or board."""
        own, sync = self.core.desk.view(self.key, part), self.core.desk.view(self.key, "sync")
        if own not in ("ok", "idle"):
            return own
        if sync not in ("ok", "idle") and part not in self.sync_got:
            return sync
        return "ok" if self.parts[part]["at"] else "idle"

    def _question(self, line):
        self.last_command_at = time.time()
        msg_id = self.pipe.send(line)
        if msg_id is not None:
            self.core.desk.ours.add(msg_id)     # not something the person wrote

    def can_sync(self):
        return self.pipe.kind == MESH and self._release_from(SYNC_FROM_BETA) and self.no_sync_cmd != self._release()

    def _release(self):
        return (self.store.stump_node(self.key) or {}).get("release") or ""

    def sync(self):
        """People, rooms and billboard with one question (Stump 1.0.0-beta.163), which also says
        "I'm here". We send the hash of what we have; what differs comes back, in two messages at most."""
        def go():
            self.sync_now, self.sync_got, self.sync_half, self.sync_tries = {}, set(), 0.0, 0
            self.sync_announced = False
            self._send_sync()
        self.core.desk.ask(self.key, "sync", go, tick=self._sync_tick)

    def _send_sync(self):
        self.sync_sent_at = time.time()
        self._question("/sync " + " ".join(self.parts[p]["hash"] or "-" for p in PARTS))

    SYNC_REST_S = 15                    # the other half of the answer: asked for after this
    SYNC_AGAIN_S = 12                   # "[SYNC] ?": the Stump answers once every 10 s
    SYNC_TRIES = 3

    def _sync_tick(self):
        """While it waits. Half of it came: ask for the rest, by the hashes of what we have. Nothing at
        all: the Stump may not have our key or our route any more, so we announce, once."""
        now = time.time()
        if self.sync_half:
            if now > self.sync_half and self.sync_tries < self.SYNC_TRIES:
                self.sync_half, self.sync_tries = now + self.SYNC_REST_S, self.sync_tries + 1
                self.core.desk.again(self.key, "sync")
                self._send_sync()
        elif not self.sync_announced and now - self.sync_sent_at > self.core.desk.SLOW_S:
            self.sync_announced = True
            if now - getattr(self.core, "last_announce", 0) > self.ANNOUNCE_GAP_S:
                self.core.announce()

    def _sync_answer(self, lines, verified):
        """The Stump's "[SYNC] …", "[ROOMS …] …" and "[BOARD …] …" lines, each by itself worth taking,
        in any order and however late. Only signed by the Stump."""
        if not lines or not lines[0]["kind"].startswith("sync") or self.batch_room is not None:
            return False
        if not verified:
            return True
        now, waiting = time.time(), self.core.desk.open(self.key, "sync")
        for p in lines:
            if p["kind"] == "sync_later":
                self.sync_half = now + self.SYNC_AGAIN_S
            elif p["kind"] == "sync":
                self._sync_said(p, [x for x in lines if x["kind"] in ("people", "people_more")])
            elif p["kind"] == "sync_rooms":
                known = {r["name"]: r for r in (self.store.stump_node(self.key) or {}).get("rooms", [])}
                rooms = {r["name"]: dict(r, topic=(known.get(r["name"]) or {}).get("topic") or "") for r in p["rooms"]}
                self._save(rooms=sorted((dict(known, **rooms) if p["more"] else rooms).values(), key=lambda r: r["name"]))
                self._keep_part("rooms", {"more": p["more"]}, p["hash"])
                self._part_in("rooms")
            elif p["kind"] == "sync_board":
                self._keep_part("board", {"count": p["count"], "id": p["id"], "title": p["title"]}, p["hash"])
                self._board_on()
                self._part_in("board")
        rest = [x for x in PARTS if self.sync_now.get(x, "-") not in ("-", self.parts[x]["hash"])]
        if self.sync_now and not rest:
            self.sync_half = 0.0
            self.core.desk.answered(self.key, "sync")
        elif waiting and not self.sync_half:
            self.sync_half = now + self.SYNC_REST_S
        self.store.version += 1
        return True

    def _sync_said(self, p, people):
        """Its first line: our room, its rule for voice notes, each part's hash; who's here behind it."""
        now = time.time()
        self.synced_at, self.sync_now = now, p["now"]
        # (not while a /join is on its way, nor when the Stump moved us since we asked: this is from before)
        if not (self.join_target and now - self.join_at < JOIN_WINDOW_S) and self.last_move_at < self.sync_sent_at:
            self._set_room(p["room"])
        if p["voice"] and p["voice"] != self.core.voice_rule(self.key):
            self.core.set_voice_rule(self.key, p["voice"])
        if people:
            self._people_answer(people, p["now"]["people"])
        for part in PARTS:
            if p["now"][part] == self.parts[part]["hash"]:      # as we have it: true again now
                self._keep_part(part, self.parts[part]["data"], self.parts[part]["hash"])
                if part == "people":
                    self.who = dict(self.who, at=now)
                self._part_in(part)
        if p["now"]["board"] == "-":                            # no billboard on this Stump
            self.board_lora.update(state="off", posts=[])
            self._part_in("board")
        else:
            self._board_on()

    def _board_on(self):
        if self.board_lora["state"] == "off":                   # switched on since
            self.board_lora["state"] = "idle"

    def _people_answer(self, lines, hash=None):
        """[PEOPLE] lines: everyone on the Stump with their room; the whole list comes in one message."""
        self._who_answer([[stump.bare_nick(n.rstrip("*")), p["room"], int(n.endswith("*"))]
                          for p in lines if p["kind"] == "people" for n in p["names"]], True,
                         sum(p["count"] for p in lines if p["kind"] == "people_more"), hash)

    def ask_people(self):
        """Who's on this Stump, asked by hand over LoRa (Wi-Fi polls bring it). /names lists our
        own room only, and over LoRa we're in #lora-mesh while browsers are in #main. /people lists
        every room; a Stump that doesn't know it: /names, then /rooms for how many are elsewhere."""
        if self.pipe.kind != MESH:
            return
        if self.can_sync():
            return self.sync()
        line = "/names" if self.no_people_cmd == self._release() else "/people"
        self.core.desk.ask(self.key, "people", lambda: self._ask_who(line))

    def _ask_who(self, line):
        self.who_line = line
        if line == "/names":
            self.names_quiet.add((self.room or "").lstrip("#"))     # shown on the page, not as a line
        self._question(line)

    def who_view(self):
        """The last list we have, and how the question about it goes."""
        return dict(self.who, state=self.part_state("people") if self.pipe.kind == MESH else "ok" if self.who["at"] else "idle")

    def _who_answer(self, people, everyone, more=0, hash=None):
        """`more`: how many the Stump left out (its answer is one packet)."""
        self.who = {"at": time.time(), "people": people, "all": everyone, "more": more}
        self._keep_part("people", {"people": people, "all": everyone, "more": more}, hash)
        self._part_in("people")
        self.store.version += 1             # (kept in memory only: the screen is told here)

    def refresh_rooms(self):
        """The rooms and how many are in each, asked by hand."""
        if self.pipe.kind != MESH:
            return self.command("/rooms")
        if self.can_sync():
            return self.sync()
        self.core.desk.ask(self.key, "rooms", lambda: self._question("/rooms"))

    def sync_view(self):
        """For the line at the top of the chat while a Stump is opened over LoRa: nothing to wait for,
        only what has come and what hasn't. None when there's nothing to say."""
        st = self.core.desk.view(self.key, "sync") if self.pipe.kind == MESH else "idle"
        if st in ("idle", "ok"):
            return None
        return {"state": st, **{p: p in self.sync_got for p in PARTS}}

    def command(self, line):
        self._note_join(line)
        low = line.strip().lower()
        if low in ("/names", "/who"):       # typed: its answer is a line in the room
            self.names_quiet.discard((self.room or "").lstrip("#"))
            if self.who_line == "/names":
                self.core.desk.cancel(self.key, "people")
        if low == "/rooms":
            if self.pipe.kind == MESH:
                self.core.desk.sent_by_hand(self.key, "rooms")
            self.rooms_asked_at = time.time()
        self.last_command_at = time.time()
        self.pipe.send(line, control=line.startswith("/auth"))

    BOARD_WAIT_S = 120                  # a notice we post: after this, the tab says "no answer yet" (it's still taken)
    BOARD_KEEP_S = 30 * 60              # an answer this late is still recognised (LoRa, a long post)

    @property
    def board_pending(self):
        """The oldest request still waiting, for the tab: ("list" | "item" | "post", arg, when) or None."""
        a = self.board_asked
        waiting = ([("list", a["list"][0], a["list"][1])] if a["list"] else []) + \
                  [("item", pid, t) for pid, t in a["items"].items()] + \
                  ([("post", a["post"][0], a["post"][1])] if a["post"] else [])
        return min(waiting, key=lambda w: w[2]) if waiting else None

    def board_request(self, q=""):
        """/board [words]: the newest notices (at most 5), their titles. The last list stays meanwhile."""
        q = " ".join(str(q or "").split())

        def go():
            self.board_asked["list"] = (q, time.time())
            self.board_lora["q"] = q
            self._question(f"/board {q}".rstrip())
        if self.core.desk.ask(self.key, "board", go):
            self.core.emit({"type": "changed"})

    def board_item(self, pid):
        """/board <id>: one notice, its title and body."""
        pid = str(pid).lstrip("#")

        def go():
            self.board_asked["items"][pid] = time.time()
            self._question(f"/board {pid}")
        self.board_lora["item"] = pid
        if self.core.desk.ask(self.key, "notice:" + pid, go):
            self.core.emit({"type": "changed"})

    def notices_asked(self):
        """The notices whose text was asked for: {number: queued | asking | slow | no_answer}."""
        with self.core.desk.lock:
            whats = [w for k, w in self.core.desk.items if k == self.key and w.startswith("notice:")]
        states = {w[7:]: self.core.desk.view(self.key, w) for w in whats}
        return {pid: st for pid, st in states.items() if st != "ok"}

    def board_post(self, title, body=""):
        """/post <title> | <body>: title 80, body 600 (its line breaks kept)."""
        title = " ".join(str(title or "").split())[:80]
        body = str(body or "").strip()[:600]
        if not title:
            return False
        with self.lock:
            self.board_asked["post"] = (title, time.time())
            self.board_lora["post"] = {"state": "waiting", "title": title}
        self.core.wrote()                   # (written by someone: it doesn't queue)
        self.pipe.send(f"/post {title} | {body}" if body else f"/post {title}")
        self.core.emit({"type": "changed"})
        return True

    def _board_answer(self, content):
        """An LXMF batch that answers one of our /board or /post requests, whichever and however
        late (within BOARD_KEEP_S): consumed, not a room line. -> True if it was one."""
        now = time.time()
        a = self.board_asked
        if a["list"] and now - a["list"][1] > self.BOARD_KEEP_S:
            a["list"] = None
        if a["post"] and now - a["post"][1] > self.BOARD_KEEP_S:
            a["post"] = None
        for pid in [p for p, t in a["items"].items() if now - t > self.BOARD_KEEP_S]:
            del a["items"][pid]
        if not (a["list"] or a["items"] or a["post"]):
            return False
        lines = str(content or "").split("\n")
        nonblank = [l.strip() for l in lines if l.strip()]
        if not nonblank:
            return False
        first, low = nonblank[0], nonblank[0].lower()
        b = self.board_lora
        m = stump.BOARD_LINE.match(first)

        def item_for(found):
            return next((p for p in a["items"] if p.startswith(found) or found.startswith(p)), None)

        done, answered = False, None
        if a["post"] and stump.POST_OK.match(first):                       # "✓ #id": our post is in
            b["post"] = {"state": "ok", "id": stump.POST_OK.match(first).group(1), "title": a["post"][0]}
            a["post"] = None
            done = True
        elif a["list"] and all(stump.BOARD_LINE.match(l) for l in nonblank) and \
                (len(nonblank) > 1 or not item_for(m.group(1))):            # the titles (every line one)
            b.update(state="ok", posts=[{"id": x.group(1), "title": x.group(2)}
                                        for x in (stump.BOARD_LINE.match(l) for l in nonblank)], at=now)
            self._board_listed(a["list"][0])
            a["list"] = None
            done, answered = True, "board"
        elif m and item_for(m.group(1)):                                  # "#id title" + its text
            pid = item_for(m.group(1))
            start = next(i for i, l in enumerate(lines) if l.strip())
            b["items"][pid] = {"id": pid, "title": m.group(2), "body": "\n".join(lines[start + 1:]).strip()}
            del a["items"][pid]
            done, answered = True, "notice:" + pid
        elif any(x in low for x in stump.BOARD_GONE) and any(p in first for p in a["items"]):
            pid = next(p for p in a["items"] if p in first)
            b["items"][pid] = {"id": pid, "gone": True}
            del a["items"][pid]
            done, answered = True, "notice:" + pid
        elif any(x in low for x in stump.BOARD_OFF):
            b.update(state="off", posts=[], at=now)
            for pid in list(a["items"]):
                self.core.desk.answered(self.key, "notice:" + pid)
            a.update(list=None, post=None, items={})
            done, answered = True, "board"
        elif a["list"] and any(x in low for x in stump.BOARD_NOTHING):
            b.update(state="empty", posts=[], at=now)
            self._board_listed(a["list"][0])
            a["list"] = None
            done, answered = True, "board"
        elif a["post"] and len(nonblank) == 1 and not m and \
                not first.startswith(("<", "[DM]", "*", "✓ ", "✗ ", "→ ", "✎ ", "=", "?", "⊖", "⊘")):
            b["post"] = {"state": "refused", "message": first, "title": a["post"][0]}  # why it wasn't posted
            a["post"] = None
            done = True
        if answered:
            self.core.desk.answered(self.key, answered)
        if done:
            self.core.emit({"type": "changed"})
        return done

    def _board_listed(self, q):
        """The list came: kept with the Stump's hash of the billboard, to tell when there's something new."""
        b = self.board_lora
        b["hash"] = None if q else self.parts["board"]["hash"]
        if not q:
            self.store.keep_part(self.key, "notices", b["hash"], b["at"], b["posts"])

    def send_dm(self, nick, text):
        nick, text = nick.strip().lstrip("~"), text.strip()
        if not nick or not text:
            return None
        ts = time.time()
        dm_id = self.store.add_dm(self.key, nick, True, text, "pending", ts=ts)
        self._dm_out(dm_id, nick, text, ts)
        return dm_id

    def _dm_out(self, dm_id, nick, text, ts):
        """`ts`: when it was written. With the text and the two keys it makes the message's id, the
        same over Wi-Fi and LoRa and when it's sent again: someone who has it already sees it once."""
        if self.pipe.kind == MESH:              # LoRa: straight to them, sealed, when we know who they are
            self._by_lora(dm_id, nick, lambda p: self.core.send_direct(
                dm_id, p["addr"], p["pub"], text, ts, page=self._where(p) == "page", lost=lambda: self._no_receipt(nick)),
                lambda: self._dm_through(dm_id, nick, text, ts))
        else:
            self._dm_through(dm_id, nick, text, ts)

    def resend(self, nick, dm_id):
        """A message that didn't get through, again (a tap on it). One that may have arrived keeps
        its place and its time, so its id (_dm_out). One that never left goes as a new one. Of a voice
        note in pieces, only the rest: the other side puts it with what it has. -> its id, or None."""
        nick = (nick or "").strip().lstrip("~")
        with self.lock:                         # (two quick taps: once)
            row = self.store.dm(dm_id)
            if not row or not row["outgoing"] or row["state"] not in ("failed", "unconfirmed"):
                return None
            voice, reason = row["audio_mode"] is not None, row["reason"] or ""
            mode, data = self.store.dm_audio(dm_id) if voice else (None, None)
            if voice and not data:
                return None
            anew = row["state"] == "failed" and not reason.startswith(NOT_WHOLE)
            if anew:
                self.store.drop_dm(dm_id)
            else:
                self.store.update_dm(dm_id, node=self.key, state="pending", reason=None)
        if anew:
            return self.send_voice_dm(nick, mode, data) if voice else self.send_dm(nick, row["body"])
        there = re.fullmatch(r"(\d+)/\d+", reason)
        if voice:
            self._voice_out(dm_id, nick, mode, data, row["ts"], int(there.group(1)) if there else 0)
        else:
            self._dm_out(dm_id, nick, row["body"], row["ts"])
        return dm_id

    def _dm_through(self, dm_id, nick, text, ts):
        """Through the Stump: over Wi-Fi sealed on its way out, over LoRa as it is."""
        self.last_sent = {"kind": "dm", "id": dm_id, "text": text, "at": ts}
        if self.pipe.kind == MESH:
            self.core.wrote()
        if hasattr(self.pipe, "send_dm"):
            msg_id = self.pipe.send_dm(nick, text, dm_id, ts)
        else:
            msg_id = self.pipe.send(f"/msg {nick} {text}")
        if msg_id:
            self.store.update_dm(dm_id, msg_id=msg_id)

    def _by_lora(self, dm_id, nick, direct, through):
        """`direct(person)` when we know who they are. If not, the Stump is asked first and the
        message waits. `through()`, unsealed from the Stump, only when it says it has no key for
        them (or can't be asked): never because nothing answered."""
        def go():
            person = self.direct_person(nick)
            if self._new_key(nick):
                self.dm_failed(dm_id, f"not sent: {KEY_CHANGED}")
            elif person:
                direct(person)
            elif not self._can_ask_key(nick) or a and a["state"] == "none":
                through()
            else:
                self.dm_failed(dm_id, "not sent: the Stump didn't say who they are; tap to send again")
        a = None
        if not self._new_key(nick) and not self.direct_person(nick) and self._can_ask_key(nick):
            a = self.ask_key(nick, sending=True)
            with self.lock:
                if a["state"] == "asking":
                    a["after"].append(go)       # in the order they were written
                    return
        go()

    def direct_person(self, nick):
        """Over LoRa: this person's key, when we may write to their own address. Only a key the
        Stump gave us over Wi-Fi: a name in an announce proves nothing. And only by a Stump that
        carries it (1.0.0-beta.156). -> {pub, addr} or None."""
        if self.pipe.kind != MESH:
            return None
        return self._held_key((nick or "").lstrip("~")) if self._release_from(DIRECT_FROM_BETA) else None

    def _release_from(self, beta):
        """Is this Stump's release (its beacon says) this one or later?"""
        return any((stump.release_beta((self.store.stump_node(k) or {}).get("release")) or 0) >= beta
                   for k in self.core.same_stump(self.key))

    def _held_key(self, nick):
        """The key we trust for this person at this Stump, whichever way we got it: Wi-Fi or LoRa."""
        return next((r for r in (self.store.stump_key(k, nick) for k in self.core.same_stump(self.key)) if r), None)

    def _learn_key(self, nick, pub, addr, where=None):
        """The first key seen for a person is kept, whichever way it came. -> "new", "same" or
        "changed" (another one is held: the person has to take it)."""
        held, state = self._held_key(nick), "same"
        if held is None:
            self.store.remember_stump_key(self.key, nick, pub, addr)
            held, state = {"node": self.key, "pub": pub}, "new"
        elif held["pub"] != pub:
            return "changed"
        self.store.set_key_kind(held["node"], nick, where)
        self.core.know_person(addr, pub)
        if where == "page" or self.core._takes_one_packet(addr):
            self.core.to_stump(addr, self.key, nick)    # in a browser: what they wrote us belongs here
        return state

    def _where(self, person):
        """Where this person's address is: "page" (a browser: one packet at a time), "app", or None."""
        return person.get("kind") or ("page" if self.core._takes_one_packet(person["addr"]) else None)

    # ---------------------------------------------------------------- who someone is, asked over LoRa
    # /key bob (Stump 1.0.0-beta.159): the Stump sends us bob's own announce, then "[KEY] bob <address>
    # page|app". So two people who only have LoRa are sealed from their first message, without having
    # met on the Stump's Wi-Fi. Each question is airtime: asked when a conversation opens or a message
    # leaves, once, and kept for this run.
    KEY_WAIT_S = 100                    # an answer over LoRa
    KEY_AGAIN_S = 7                     # after "?" (their Stump is being asked): ask again
    KEY_TRIES = 6
    KEY_ANNOUNCE_S = 45                 # their announce, if it didn't come with the answer
    KEY_KEEP_S = 3600                   # an open conversation doesn't ask again before this
    KEY_NONE_S = 300                    # ...a message does: "no key" may not be true any more
    KEY_LATE_S = 900                    # an answer this late is still taken

    def _can_ask_key(self, nick):
        return bool(nick) and self.pipe.kind == MESH and self._release_from(KEY_FROM_BETA) and " " not in nick \
            and nick not in self.bots and nick != self.my_nick() and self._thread_for_stump(nick) is None

    def _key_state(self, nick):
        return self.core.desk.view(self.key, "key:" + nick.lower())

    def ask_key(self, nick, sending=False, older=None):
        """Ask who `nick` is, unless it's being asked or was lately. -> {"state": asking | known |
        none (no key) | changed | no_answer, "new": their new key, "where", "after": what waits for it}."""
        if older is None:
            older = self.KEY_NONE_S if sending else self.KEY_KEEP_S
        with self.lock:
            a = self.key_asked.get(nick.lower())
            if a and a["state"] == "asking" and sending:
                self.core.desk.hurry(self.key, "key:" + nick.lower())       # a message waits for it
            if a and (a["state"] == "asking" or time.time() - a["at"] < older
                      and not (sending and a["state"] != "none")):
                return a
            a = {"nick": nick, "state": "asking", "at": time.time(), "new": (a or {}).get("new"), "said": None,
                 "came": threading.Event(), "after": [], "settled": threading.Event(), "went": threading.Event()}
            self.key_asked[nick.lower()] = a

        def go():
            a["went"].set()
            self._question(f"/key {nick}")
        self.core.desk.ask(self.key, "key:" + nick.lower(), go, now=sending, rank=0)
        threading.Thread(target=self._ask_key, args=(a,), daemon=True, name="stump-who-is").start()
        return a

    def _ask_key(self, a):
        state, what = "no_answer", "key:" + a["nick"].lower()
        try:
            a["went"].wait(self.KEY_LATE_S)     # its turn
            for _ in range(self.KEY_TRIES):
                if not a["came"].wait(self.KEY_WAIT_S) or self.closed:
                    break
                if a["said"]["where"] != "?":
                    self.core.desk.answered(self.key, what)
                    state = self._key_said(a, a["said"])
                    break
                a["came"].clear()
                if not a["came"].wait(self.KEY_AGAIN_S):
                    self.core.desk.again(self.key, what)
                    self._question(f"/key {a['nick']}")
        except Exception as e:
            RNS.log(f"/key {a['nick']} on {self.key} failed: {e}", RNS.LOG_WARNING)
        if state == "no_answer":
            self.core.desk.gave_up(self.key, what)
        self._key_settled(a, state)

    def _key_answer(self, p):
        """The Stump's "[KEY] …" line, whole and signed by it. One we didn't ask for says nothing."""
        a = self.key_asked.get(p["nick"].lower())
        if a is None:
            return
        if a["state"] == "asking":
            a["said"] = p
            a["came"].set()
        elif a["state"] == "no_answer" and p["where"] != "?" and time.time() - a["at"] < self.KEY_LATE_S:
            self.core.desk.answered(self.key, "key:" + a["nick"].lower())
            threading.Thread(target=lambda: self._key_settled(a, self._key_said(a, p)), daemon=True,
                             name="stump-who-is").start()

    def _key_said(self, a, p):
        if p["where"] == "-":
            return "none"
        # Their key is in their announce, which carries its own proof: the address is made from the key.
        ident = self.core._recall(bytes.fromhex(p["addr"]), wait=self.KEY_ANNOUNCE_S)
        pub = ident.get_public_key().hex() if ident else None
        if not pub or p["addr"] == self.core.address or e2e.addr_for(pub) != p["addr"]:
            return "no_answer"
        if self._learn_key(a["nick"], pub, p["addr"], p["where"]) == "changed":
            a["new"] = pub
            return "changed"
        self._open_waiting(a["nick"])
        return "known"

    def take_word(self, nick, pub, addr):
        """This Stump's signed word, in someone's own message, that they're `nick` here, in a browser:
        as good as the answer to /key. A known name with another key waits for the person. Someone we
        know under another name here has a new one: their conversation follows. -> "stump" or "changed"."""
        if e2e.addr_for(pub) != addr:
            return None
        before = self.store.person_at(addr)
        state = self._learn_key(nick, pub, addr, "page")
        if state == "changed":
            with self.lock:
                a = self.key_asked.setdefault(nick.lower(), {"nick": nick, "state": "changed", "said": None, "after": [],
                                                             "came": threading.Event(), "went": threading.Event(),
                                                             "settled": threading.Event()})
                a.update(new=pub, at=time.time())
                if a["state"] != "asking":
                    a["state"] = "changed"
            return state
        if before and before["at"] and before["nick"].lower() != nick.lower() and before["node"] in self.core.same_stump(self.key):
            self._fold_renamed({before["nick"]: nick})
        self._open_waiting(nick)
        return "stump"

    def _key_settled(self, a, state):
        with self.lock:
            a["state"], a["at"] = state, time.time()
            waiting, a["after"] = a["after"], []
        a["settled"].set()
        for go in waiting:
            go()
        self.store.version += 1             # (kept in memory only: the screen is told here)

    def who_has(self, nick, wait):
        """The address of whoever has this name at this Stump, by its own word. Waits for the
        answer: not from the screen's thread. -> (known | changed | none | no_answer, address or None)."""
        if self.pipe.kind == WIFI:
            st = self.ensure_peer_key(nick)
            if st["state"] == "changed":
                return "changed", e2e.addr_for(st["new_pub"])
            held = self._held_key(nick) if st["state"] == "locked" else None
            return ("known", held["addr"]) if held else ("no_answer" if st["state"] == "waiting" else "none", None)
        if not self._can_ask_key(nick):
            return "none", None
        a = self.ask_key(nick, older=60)
        a["settled"].wait(wait)
        new, held = self._new_key(nick), self._held_key(nick)
        if new:
            return "changed", e2e.addr_for(new)
        if a["state"] == "known" and held:
            return "known", held["addr"]
        return ("none" if a["state"] == "none" else "no_answer"), None

    def _new_key(self, nick):
        """A key the Stump gives for them over LoRa that isn't the one we trust, until it's taken."""
        new = (self.key_asked.get(nick.lower()) or {}).get("new")
        held = self._held_key(nick) if new else None
        return new if held and held["pub"] != new else None

    def _no_receipt(self, nick):
        """Nothing came back from their address: they may have another one now."""
        if self._can_ask_key(nick):
            self.ask_key(nick, older=600)

    def lora_status(self, nick):
        """A private conversation's encryption, when it goes over LoRa: for the icon by its menu."""
        nick = (nick or "").lstrip("~")
        new = self._new_key(nick)
        if new:
            return {"state": "changed", "via": "lora", "mine": True, "code": self._safety_code(new), "new_pub": new}
        person = self.direct_person(nick)
        if person:
            return {"state": "locked", "via": "lora", "mine": True, "code": self._safety_code(person["pub"])}
        if not self._can_ask_key(nick):
            return {"state": "lora"}
        state = self.ask_key(nick)["state"]
        if state == "none":
            return {"state": "lora", "why": "no_key"}
        why = self._key_state(nick) if state == "asking" else "no_answer"       # queued | asking | slow
        return {"state": "waiting", "via": "lora", "why": why if why in WAITING else "asking" if state == "asking" else why}

    def _key_to_seal(self, nick):
        """Over Wi-Fi. -> (their key, as ensure_peer_key gives it, None); (None, None) when this person
        has no key (it goes as is, and the conversation says so); or (None, why nothing may go)."""
        for _ in range(12):                     # their Stump may still be asked for the key
            st = self.ensure_peer_key(nick)
            if st["state"] != "waiting":
                break
            time.sleep(1.5)
        if st["state"] == "changed":
            return None, KEY_CHANGED
        if st.get("warn"):
            return None, st["warn"]
        if st["state"] == "waiting" and not st.get("asking"):
            return None, "couldn't ask the Stump for their key; tap to send again"
        return (st if st["state"] == "locked" else None), None

    def seal_dm(self, nick, text, ts):
        """-> ([(sealed, our own sealed copy), ...], None): one, or several for someone on LoRa;
        (None, None) or (None, why not) as _key_to_seal."""
        st, no = self._key_to_seal(nick)
        if st is None:
            return None, no
        me, mine = self.core.identity, self.core.identity.get_public_key().hex()
        addr, out = e2e.addr_for(st["pub"]), []
        for i, piece in enumerate(e2e.cut(text, int(st["max"])) if st.get("max") else [text]):
            at = ts + i / 1000                  # (each its own time: two equal pieces aren't a repeat)
            out.append((e2e.seal(me, st["pub"], addr, self.core.address, piece, at),
                        e2e.seal(me, mine, self.core.address, self.core.address, piece, at)))
            if len(out[-1][0]) > e2e.MAX_SEALED:
                return None, "too long to seal: make it shorter"
        return out, None

    def seal_voice(self, nick, mode, data, ts):
        """-> ({"pieces": in pieces for LoRa?, "bodies": [what to POST, ...], "copy": sealed to us,
        "ms"}, None); (None, None): as is, no key for them or an older Stump; or (None, why not)."""
        from .audio import duration_ms
        st, no = self._key_to_seal(nick)
        if st is None:
            return None, no
        for _ in range(12):                     # their Stump may still be asked how
            plan = self.pipe.voice_plan(nick)
            if plan is None:
                return None, None
            if not plan.get("asking"):
                break
            time.sleep(1.5)
        if plan.get("no") or plan.get("asking"):
            return None, str(plan.get("no") or "their Stump didn't answer; send it again")
        me, label = self.core.identity, voice_label(mode, data)
        to = (me, st["pub"], e2e.addr_for(st["pub"]), self.core.address)
        whole = e2e.note_fields(mode, data)
        if plan.get("lora"):
            try:
                cut = e2e.cut_note(mode, data, _note_number(data, ts))
            except ValueError:
                return None, "too long for LoRa: record a shorter one"
            bodies = [b""]                      # each piece behind its length, as many as fit in a request
            for i, (text, fields) in enumerate(cut):
                raw = e2e.seal_note(*to, text, fields, ts + i / 1000)
                if len(bodies[-1]) + 2 + len(raw) > VOICE_REQUEST_MAX:
                    bodies.append(b"")
                bodies[-1] += len(raw).to_bytes(2, "big") + raw
        else:
            bodies = [e2e.seal_note(*to, label, whole, ts)]
            if len(bodies[0]) > VOICE_SEALED_MAX:
                return None, "too long to seal: record a shorter one"
        copy = e2e.seal_note(me, me.get_public_key().hex(), self.core.address, self.core.address, label, whole, ts)
        return {"pieces": bool(plan.get("lora")), "bodies": bodies, "copy": copy, "ms": duration_ms(mode, data) or 0}, None

    def voice_to(self, nick):
        """Can a voice note go to `nick` from here, the way it would go now? Each Stump's admin
        decides about LoRa. -> {"ok": True}, or {"ok": False, "why": "stump" (none over LoRa on
        this one) | "person" (not to them: "said", the Stump's words)}. Yes when it doesn't say."""
        if self.pipe.kind == MESH:
            return {"ok": True} if self.core.voice_rule(self.key) != "off" else {"ok": False, "why": "stump"}
        plan = self.pipe.voice_plan((nick or "").lstrip("~")) or {}
        if not plan.get("no") or plan.get("unknown"):
            return {"ok": True}
        # ("✗ No voice notes to LoRa here (the admin's setting): not sent." Nothing was: without that.)
        said = re.sub(r"\s*:[^:]{1,20}\.$", ".", str(plan["no"]).lstrip("✗ "))
        return {"ok": False, "why": "person", "said": said[:200]}

    def voice_mode_to(self, nick, mode):
        """The codec for a voice note to `nick`, asked before it's encoded: `mode`, the one chosen,
        unless it's Opus and would go over LoRa in pieces. Then Codec 2: 15 s are 9 pieces, not 50."""
        from .audio import OPUS_OGG, VOICE_DEFAULT_CODEC2
        nick = (nick or "").lstrip("~")
        if mode != OPUS_OGG:
            return mode
        if self.pipe.kind == WIFI:
            plan = self.pipe.voice_plan(nick) or {}
            return VOICE_DEFAULT_CODEC2 if plan.get("lora") and plan.get("mode") != OPUS_OGG else mode
        person = self.direct_person(nick)
        if person:
            return mode if self._where(person) == "app" else VOICE_DEFAULT_CODEC2
        a = self.key_asked.get(nick.lower())
        return VOICE_DEFAULT_CODEC2 if self._can_ask_key(nick) and not (a and a["state"] == "none") else mode

    def voice_sealed(self, dm_id):
        self.store.update_dm(dm_id, sealed=1)

    @_while_open
    def voice_refused(self, dm_id, nick, replies):
        """The Stump didn't take a sealed voice note: its answer, in words for this note."""
        said = next((r.strip() for r in replies if r.strip()), "the Stump didn't take it")
        self.store.update_dm(dm_id, state="failed", reason=(
            "too many voice notes too fast; wait a little and send again" if said.startswith("⧗")
            else f"no one here is called {nick}" if said.startswith("⊖")
            else "this Stump takes private messages from verified people: tap ‘Verify me’, then send again"
            if said in stump.AUTH_REQUIRED else said.lstrip("✗ ")[:200]))

    @_while_open
    def dm_sent(self, dm_id, kept, asked):
        """The Stump took it. `kept`: its message ids, and whether they wait for their reader there."""
        waiting = {str(i) for i, held in kept.items() if held}
        if waiting:
            self._held_dms[dm_id] = (waiting, time.time())
        self.store.update_dm(dm_id, state="sent")

    def _still_held(self, held, asked):
        """What the Stump still keeps for someone (its poll): one that's gone from there was given
        to them. A poll that left before the message can't tell."""
        for dm_id, (ids, since) in list(self._held_dms.items()):
            if asked > since and not any(str(i) in held for i in ids):
                self._held_dms.pop(dm_id, None)
                self.store.update_dm(dm_id, state="delivered")

    @_while_open
    def on_boot(self, boot):
        """The Stump started again (Stump 1.0.0-beta.155): its numbers start from 1, and what it
        kept in memory is gone, so nothing says our waiting messages arrived. -> True if it did."""
        if not boot or boot == self.boot:
            return False
        first, self.boot = self.boot is None, boot
        if first:
            return False
        self._held_dms.clear()
        self._poll_from_zero()
        # Our name went with it, and a Stump that doesn't ask for the greeting won't say so: we'd be
        # "firefly-xxxx" to everyone there (28 Dec, Team Stump).
        self.greet(force=True)
        return True

    @_while_open
    def dm_failed(self, dm_id, why):
        self.store.update_dm(dm_id, state="failed", reason=why)

    @_while_open
    def dm_not_sent(self, dm_id, said, why):
        """No answer that counts. `why` an Unsure: it may have arrived, so it isn't "not sent"."""
        if isinstance(why, Unsure) and said != NOT_WHOLE:
            self.store.update_dm(dm_id, state="unconfirmed", reason=None)
        else:
            self.store.update_dm(dm_id, state="failed", reason=f"{said}: {why}")

    def trust_key(self, nick, pub):
        """The person compared the code and takes this new key: the one they were shown, no other.
        What came sealed with it meanwhile is opened now."""
        nick = (nick or "").lstrip("~")
        addr = e2e.addr_for(pub)
        for k in self.core.same_stump(self.key):        # whichever side we had the old one from
            self.store.replace_stump_key(k, nick, pub, addr)
        self._learn_key(nick, pub, addr)
        self._open_waiting(nick)

    def _unseal_from(self, nick, blob):
        """Open a sealed message with the key we trust for `nick` at this Stump, whichever way we
        got it (learned over Wi-Fi, it opens what comes over LoRa too). -> dict or None."""
        for k in self.core.same_stump(self.key):
            row = self.store.stump_key(k, nick)
            if row is None:
                continue
            try:
                opened = e2e.unseal(self.core.identity, blob, from_pub_hex=row["pub"])
            except Exception:
                continue
            if opened["from_addr"] == row["addr"]:
                return opened
        return None

    def _open_waiting(self, nick):
        """Their key is known now: open what came sealed before it was."""
        keys = self.core.same_stump(self.key)
        for w in self.store.sealed_dms(keys, nick):
            opened = self._unseal_from(nick, w["reason"])
            if opened is None:
                continue
            if opened.get("piece"):                 # part of a voice note: with the others
                self.store.drop_dm(w["id"])
                self.core.take_piece(opened["from_addr"], opened["piece"], opened["ts"], person={"node": self.key, "nick": nick})
                continue
            voice = opened.get("voice")
            text = voice_label(*voice) if voice else opened["text"]
            if self.store.has_dm(keys, nick, text, opened["ts"]):
                self.store.drop_dm(w["id"])         # it came by another way meanwhile
            else:
                self.store.open_sealed(w["id"], text, opened["ts"], audio=voice)

    # ---------------------------------------------------------------- E2E over Wi-Fi: keys
    def register_key_soon(self):
        """Register our sealing key in the background, unless an attempt is already running.
        Safe to call on every poll that shows e2e:false: one at a time, and after a miss it waits
        (4 s, 8 s ... up to 60 s), since each try costs the Stump a signature check."""
        if self.pipe.kind != WIFI or not hasattr(self.pipe, "register_key"):
            return
        if self._e2e_registering or time.monotonic() < self._e2e_next_try:
            return
        self._e2e_registering = True
        threading.Thread(target=self._register_key, daemon=True, name="stump-e2e-key").start()

    def _register_key(self):
        """Give this Stump our sealing key (Wi-Fi only). Self-healing: `register_key_soon` calls it
        on connect and again whenever a poll reports e2e:false (a failed first try or a Stump
        restart), so a single transient miss no longer leaves the thread stuck at "not secure"."""
        try:
            if self.pipe.kind != WIFI or not hasattr(self.pipe, "register_key"):
                return
            try:
                self.e2e_registered = self.pipe.register_key(self.core.identity)
            except Exception:
                self.e2e_registered = False
            if self.e2e_registered:
                self._e2e_misses, self._e2e_next_try = 0, 0.0
            else:
                self._e2e_misses += 1
                self._e2e_next_try = time.monotonic() + min(60, 2 ** min(self._e2e_misses + 1, 6))
        finally:
            self._e2e_registering = False

    def _safety_code(self, their_pub):
        try:
            return e2e.safety_code(self.core.identity.get_public_key().hex(), their_pub)
        except Exception:
            return ""

    def ensure_peer_key(self, nick):
        """When a DM with `nick` opens, fetch, verify and remember their sealing key. -> a status
        dict for the thread: locked (+ code), waiting (ask again shortly), not_secure, or changed
        (+ code, the person must accept the new key). Keeps the key we already hold if the Stump is
        unreachable or now says it has none (never drops to unsealed silently)."""
        nick = (nick or "").lstrip("~")
        if self.pipe.kind != WIFI or not hasattr(self.pipe, "fetch_key") or not nick:
            return {"state": "not_secure"}
        held = self._held_key(nick)
        n, ans = self.pipe.fetch_key(nick)
        if ans is None:                                 # unreachable right now
            return {"state": "locked", "code": self._safety_code(held["pub"]), "pub": held["pub"]} if held \
                else {"state": "waiting"}
        pub = ans.get("pub")
        if not pub:                                     # 404: the Stump has no key for them
            if held:
                return {"state": "locked", "code": self._safety_code(held["pub"]), "pub": held["pub"]}
            return {"state": "waiting", "asking": True} if ans.get("asking") else {"state": "not_secure"}
        if ans.get("sig"):                              # a signing Stump: the answer must check out
            if not self.stump_pub or not e2e.verify_key_answer(
                    self.stump_pub, n, nick, ans.get("nick", ""), pub, ans["sig"]):
                return {"state": "not_secure", "warn": "the Stump's signature on this key doesn't check out"}
        # else an older Stump doesn't sign: use the key; comparing the code is the check.
        addr = e2e.addr_for(pub)
        if self._learn_key(nick, pub, addr, "app" if ans.get("via") == "lora" else None) == "changed":
            return {"state": "changed", "code": self._safety_code(pub), "new_pub": pub, "old_pub": held["pub"]}
        self._open_waiting(nick)
        return {"state": "locked", "code": self._safety_code(pub), "pub": pub, "addr": addr,
                "max": ans.get("max") if isinstance(ans.get("max"), int) and ans["max"] > 0 else None}

    def send_voice_dm(self, nick, mode, data):
        """A voice note as a DM: Opus or Codec 2, as for any chat. Sealed like a text: over Wi-Fi on
        its way out, over LoRa straight to the person. Without their key, relayed as it is, and
        pending until its [DM] <me>: ♪ … line."""
        from .audio import STUMP_MAX_VOICE_BYTES, valid_voice
        nick, data, mode = nick.strip().lstrip("~"), bytes(data), int(mode)
        if not nick or not valid_voice(mode, data) or len(data) > STUMP_MAX_VOICE_BYTES:
            raise ValueError("a voice DM is 0.6 to 15 s of Opus or Codec 2, at most 16 KB")
        ts = time.time()
        dm_id = self.store.add_dm(self.key, nick, True, voice_label(mode, data), "pending", ts=ts, audio=(mode, data))
        self._voice_out(dm_id, nick, mode, data, ts)
        return dm_id

    def _voice_out(self, dm_id, nick, mode, data, ts, start=0):
        """`start`: the first piece to send, when it goes in pieces and the others are there."""
        if self.pipe.kind == MESH:
            if not self.voice_to(nick)["ok"]:
                return self.dm_failed(dm_id, f"not sent: {NO_VOICE}")
            self._by_lora(dm_id, nick, lambda p: self._voice_direct(dm_id, nick, p, mode, data, ts, start),
                          lambda: self._voice_through(dm_id, nick, mode, data, ts))
        else:
            self._voice_through(dm_id, nick, mode, data, ts)

    def _voice_through(self, dm_id, nick, mode, data, ts):
        # The node refuses a voice note with a sentence, not a token: remember when we
        # sent, so such a sentence can fail this note with its words.
        self.voice_sent_at[dm_id] = time.time()
        self.last_sent = {"kind": "voice", "id": dm_id, "text": None, "at": time.time()}
        if self.pipe.kind == MESH:
            self.core.wrote()
        msg_id = self.pipe.send_voice(nick, mode, data, dm_id, ts)
        if msg_id:
            self.store.update_dm(dm_id, msg_id=msg_id)

    def _voice_direct(self, dm_id, nick, person, mode, data, ts, start=0):
        """In pieces unless we know they're in an app: every app plays a Codec 2 piece, and a
        browser takes nothing else."""
        self.voice_sealed(dm_id)
        try:
            self.core.send_direct_voice(dm_id, person["addr"], person["pub"], mode, data, self._where(person) != "app",
                                        _note_number(data, ts), start, lost=lambda: self._no_receipt(nick))
        except ValueError:
            self.dm_failed(dm_id, "not sent: too long for LoRa; record a shorter one")

    def start_auth(self, quiet=False):
        if self.pipe.kind == MESH and not self.core.can_reach(self.pipe.address):
            # No radio and no other way to this Stump: the challenge could never arrive.
            self._save(auth="failed", auth_detail="no radio, and no other way to reach this Stump")
            self._verify_set("failed", "no radio, and no other way to reach this Stump")
            return False
        if self.pipe.kind == WIFI and self.store.greets_with_code((self.store.stump_node(self.key) or {}).get("lxmf")):
            self.greet(force=True)              # its greeting is /hello, and nothing else any more
            return True
        with self.lock:
            if self.auth and self.auth.busy and time.time() - self.auth.started < stump.AUTH_WINDOW_S + 30:
                return False
            self.auth = stump.AuthSession(self.key)
            self.auth_quiet = quiet             # on connecting: no lines in the room, no "failed"
            self.auth_before = (self.store.stump_node(self.key) or {}).get("auth")
            line = self.auth.start()
        self._save(auth="waiting", auth_detail="")
        self._verify_set("verifying")
        self.pipe.send(line, control=True)
        return True

    def _verify_set(self, state, detail=""):
        self.verify = {"state": state, "detail": detail or "", "at": time.time()}

    def verify_now(self, again=False):
        """Entering this Stump: prove who we are unless it's done (or on its way). `again`:
        after a failure (Try again). -> the verify state."""
        st = self.verify["state"]
        if again:
            self._here()                        # entering: over LoRa, tell the Stump we're here
            self._wifi_check_room()
        if st in ("ok", "not_needed"):
            return dict(self.verify)
        if st == "verifying" and time.time() - self.verify["at"] < stump.AUTH_WINDOW_S + 40:
            return dict(self.verify)
        if st == "failed" and not again:     # entering (or Try again) asks anew; a poll only reads
            return dict(self.verify)
        if self._already_verified():
            # Already verified (Nov 13), or a beta.71+ Stump over LoRa: straight in, no /auth or
            # /hello. Whatever `again` says: the app enters with again=True (Nov 16 fix).
            self._verify_set("ok")
            return dict(self.verify)
        if self.auth and self.auth.busy:
            self.auth = None                    # a stale one: start over with a fresh challenge
        self._verify_set("verifying")
        self.greet(force=True)
        return dict(self.verify)

    # A Stump keeps a LoRa client in its room 5 minutes after its last message (rrc_mesh
    # PEER_TIMEOUT), then stops sending it the room. /auth on entering used to renew that; with
    # no /auth (beta.71+, Nov 16) entering sends /names instead: one message, and the full list.
    PRESENT_S = 4 * 60

    def _here(self):
        """Entering over LoRa, quiet for PRESENT_S or more: "I'm here", a message with no text,
        so the Stump has us in the room again. One packet; the Stump answers nothing, and the
        room shows at once (Stump 1.0.0-beta.91; it was /names, and a wait for its answer).

        Which room: a Stump keeps the room of someone gone quiet for an hour (BACK_S) and puts
        them back in it; it says so ("→ #room") unless that room is #lora-mesh. Past the hour
        it's #lora-mesh, and nothing is said: so that's what we show from then on."""
        if self.pipe.kind == WIFI:
            return
        quiet = time.time() - getattr(self.pipe, "sent_at", 0)
        sync = self.can_sync() and time.time() - self.synced_at >= self.PRESENT_S
        if quiet < self.PRESENT_S and not sync:
            return
        self.here_room = None
        if quiet > self.BACK_S:
            self._landed_anew()
        # Our announce first (Nov 21): the Stump takes our message once it has our route and
        # our key, and after a while (a switch from its Wi-Fi, a quiet spell) it may not;
        # announcing by hand fixed it. Not if we announced within the last minute, nor if the Stump
        # wrote to us lately (29 Dec: it has both then; and _sync_tick announces if nothing comes back).
        heard = sync and time.time() - self.heard_us_at < self.HEARD_US_S
        if not heard and time.time() - getattr(self.core, "last_announce", 0) > self.ANNOUNCE_GAP_S:
            try:
                self.core.announce()
            except Exception as e:
                RNS.log(f"announce before entering failed: {e}", RNS.LOG_DEBUG)
        if sync:
            self.sync()                         # says "I'm here" too, and brings what changed
        else:
            self.pipe.here()

    HEARD_US_S = 20 * 60
    BACK_S = 3600               # how long a Stump keeps the room of someone gone quiet (rrc_mesh BACK_S)

    def _landed_anew(self):
        """The Stump no longer has a room for us (an hour's quiet, or it restarted): our next
        message lands us in #lora-mesh, and from beta.91 it says nothing then. It does say
        "→ #room" when it lands us anywhere else (#main from a tiered #lora-mesh, #wifi-mesh
        over a chain), and that is followed as before."""
        if self.room and not stump.same_room(self.room, MESH_LANDING_ROOM):
            self.landing = MESH_LANDING_ROOM
            self._set_room(MESH_LANDING_ROOM, ours=True)

    # Entering after a while (Nov 21): which room the Stump has us in is checked first, and
    # the room screen shows "checking" meanwhile instead of the room we last saw.
    WIFI_FRESH_S = 4            # a poll answer this recent: the room we show is the Stump's
    ANNOUNCE_GAP_S = 60         # the LoRa room check announces first, unless we did this recently
    CHECK_WIFI_S = 6            # at most this long "checking" over Wi-Fi
    CHECK_LORA_S = 30           # ...over LoRa (the /names on entering)

    def _wifi_check_room(self):
        """Entering over Wi-Fi with no poll answer for a while (a first open, a back-off after
        losing it): poll now rather than at the next turn, and show "checking" till it answers."""
        if self.pipe.kind != WIFI or time.time() - self.polled_at < self.WIFI_FRESH_S:
            return
        self.entered_at = time.time()
        wake = getattr(self.pipe, "wake", None)
        if wake is not None:
            wake.set()

    OPENING_S = 30              # a Stump that just started is open after this, whoever it still waits for
    LISTS_S = 6                 # and the lists don't hold anyone up longer than this

    def opening(self):
        """Entering over Wi-Fi, once we're verified: the short wait before the chat. -> {"done",
        "stumps": [[name, connected], ...]}: a Stump that just started is meeting the others (its
        /rrc/sync.json, 1.0.0-beta.153; the poll says it to browsers only), and its first lists."""
        now, stumps = time.time(), []
        if self.pipe.kind != WIFI:
            return {"done": True, "stumps": stumps}
        if not self.opening_at or now - self.opening_at > self.OPENING_S + 10:
            self.opening_at, self.opening_ready = now, False
        if not self.opening_ready:
            try:
                status, raw = self.pipe._call("GET", "/rrc/sync.json", timeout_ms=3000)
                d = json.loads(raw) if status == 200 else {}
                self.opening_ready = d.get("ready") is not False
                stumps = [[str(x[0]), bool(x[1])] for x in d.get("stumps") or [] if isinstance(x, list) and len(x) == 2]
            except Exception:                   # an older Stump, or it isn't answering: the chat says so itself
                self.opening_ready = True
        lists = self.polled_at > now - 60 or now - self.opening_at > self.LISTS_S
        done = self.opening_ready and lists or now - self.opening_at > self.OPENING_S
        if done:
            self.opening_at = 0.0
        return {"done": done, "stumps": [] if self.opening_ready else stumps}

    def checking_room(self):
        """Is the room we'd show still being checked with the Stump (entering after a while)?
        Over LoRa: the entering /names not answered yet; over Wi-Fi: no poll answer since
        entering. Never longer than CHECK_LORA_S / CHECK_WIFI_S."""
        now = time.time()
        if self.pipe.kind == WIFI:
            return self.entered_at > self.polled_at and now - self.entered_at < self.CHECK_WIFI_S
        return self.here_room is not None and now - self.here_at < self.CHECK_LORA_S

    def _already_verified(self):
        """Does this Stump already know it's us? Over Wi-Fi, its own word this session (the
        poll's "hello": "done"). Over LoRa, a verification it accepted before: a Stump takes
        each of our LXMF messages as proof anyway (they're signed: stumpid counts a FireFly
        over LoRa as verified), so it holds across its restarts and ours."""
        if self.pipe.kind == WIFI:
            return self.hello == "done"
        if self._lora_signed():
            return True
        # Up to Stump 1.0.0-beta.70 room tiers and /invite go by the /auth itself, which the
        # Stump forgets when it restarts: verified only under the boot id it accepted it in.
        node = self.store.stump_node(self.key) or {}
        mine = self.core.identity.hash.hex()
        boot = self.core.boots.get(self.pipe.address)
        return (node.get("auth") == "ok" and (node.get("auth_detail") or mine) == mine     # this identity
                and boot is not None and node.get("auth_boot") == boot)                  # this boot

    def _lora_signed(self):
        """Over LoRa, from Stump 1.0.0-beta.71: our signed LXMF messages are all the proof it
        needs (room tiers, /invite, /whoami included). No /auth, even the first time."""
        return self.pipe.kind != WIFI and self.core.lora_signed(self.pipe.address)

    def peer_restarted(self):
        """The Stump restarted (a new boot id in its beacon): it no longer knows we proved who we
        are. Not "verified" any more; and if we had verified this run (the Stump is in use),
        verify again now, quietly."""
        if self.pipe.kind != WIFI:
            self._landed_anew()                 # it no longer remembers the room we were in
            self.synced_at = self.heard_us_at = 0.0     # nor us, maybe: opening it asks again, after our announce
        if self._lora_signed():
            return                              # beta.71+ over LoRa: our signed messages still prove it
        was = self.verify["state"]
        self.auth = None
        self._save(auth="none", auth_detail="")
        self._verify_set("idle")
        if was == "ok":
            self.verify_now()

    def hello_needed(self):
        """The Stump asks for the greeting (a poll or a send said "hello": "required")."""
        self.hello = "required"
        self.hello_ok.clear()
        self.greet()

    def _hello_done(self):
        self.hello = "done"
        self.hello_ok.set()
        if self.verify["state"] in ("idle", "verifying") and not (self.auth and self.auth.busy):
            self._verify_set("ok")              # the Stump says it knows us: nothing to prove

    def wait_hello(self, secs=HELLO_WAIT_S):
        """For a line about to go out: True once the Stump has our greeting (or never asked)."""
        return self.hello_ok.wait(secs) if self.hello in ("required", "unknown") else True

    @staticmethod
    def _replies_answer(sent):
        return sent is not None

    def _hello_not_asked(self):
        """The Stump answered without "hello": one from before the greeting."""
        if self.hello == "unknown":
            self.hello = None
            self.hello_ok.set()

    def greet(self, force=False):
        """Say who we are: /hello (Stump 1.0.0-beta.32), else /auth (quietly) whose AUTH-OK
        sends /nick <our name> if the Stump still needs one."""
        now = time.time()
        if not force and now - self.greeted_at < GREET_EVERY_S:
            return
        self.greeted_at = now
        self.auto_auth_tried = True
        if self.pipe.kind != WIFI:
            return self.start_auth(quiet=True)
        threading.Thread(target=self._hello_exchange, daemon=True, name="stump-hello").start()

    def _hello_exchange(self):
        self._verify_set("verifying")
        name = stump.clean_nick(self.core.settings["display_name"])
        # The Stump knows "wifi" and "lora"; its "wifi" already falls back to LoRa when we leave its
        # Wi-Fi, so Automatic is "wifi" there. What we send is routed by api._reply_key.
        prefer = "lora" if self.core.settings.get("stump_prefer") == "lora" else "wifi"
        known = (self.store.stump_node(self.key) or {}).get("lxmf")
        try:
            outcome, a = self.pipe.hello(self.core.identity, name, prefer, known)
        except Exception as e:
            RNS.log(f"Stump /hello {self.key} failed: {e}", RNS.LOG_WARNING)
            outcome, a = "unreachable", None
        if self.closed:
            return
        if outcome in ("done", "name"):
            self.hello_v2 = True
            self.stump_pub = a.get("stump_pub")
            with self.lock:
                if a.get("nick"):
                    self.nick = str(a["nick"])
                self._save(auth="ok", auth_detail=self.core.identity.hash.hex(),
                           **({"nick": self.nick} if self.nick else {}))
            self._hello_done()
            self._verify_set("ok")
            # Register our sealing key for E2E (separate from /hello's proof): the Stump lists it
            # so people on this Stump can seal to us. The poll's e2e flag drives retries from here.
            self.e2e_registered = False
            self.register_key_soon()
            if outcome == "name":               # greeted, but under another name: say why
                self.store.add_line(self.key, self.room, "reply", str(a.get("message") or
                                    f"the name {name} is someone else's on this Stump: choose another in Settings"))
        elif outcome == "unsupported":
            self.hello_v2 = False
            self.start_auth(quiet=True)         # an older Stump: /auth, then /nick if it asks
        elif outcome == "forged":
            self._save(auth="failed", auth_detail="this Stump's signature doesn't check out: "
                                                  "it isn't the Stump it claims to be, so FireFly didn't introduce itself")
            self._verify_set("failed", "this Stump's signature doesn't check out: it isn't the Stump it claims to be")
        elif outcome == "older":
            why = "this Stump greets like an older version than it did before, so FireFly didn't introduce itself"
            self._save(auth="failed", auth_detail=why)
            self._verify_set("failed", why)
        elif outcome == "other":
            self._save(auth="none", auth_detail="")
            self._verify_set("failed", "another Stump answers at this address now: looking for this one")
            self.set_online(False, f"another Stump answers at this address now ({(a or {}).get('stump') or 'unknown'})")
            threading.Thread(target=self.relocate, daemon=True).start()     # find ours by its identity
        elif outcome == "refused":
            why = str((a or {}).get("message") or "the Stump refused FireFly's signature")
            self._save(auth="failed", auth_detail=why)
            self._verify_set("failed", why)
        else:   # "unreachable": the poll says so too, and the next "required" greets again
            self._verify_set("failed", self.offline_reason or "the Stump didn't answer")

    def _greeting_nick(self):
        """After AUTH-OK in a greeting: our name, unless the Stump already has it (from LoRa)."""
        name = stump.clean_nick(self.core.settings["display_name"])
        if self.hello == "required" and name:
            self.greeting_nick = f"/nick {name}"
            self.pipe.send(self.greeting_nick, control=True)

    def rename(self, name):
        """The user chose a new name in Settings: tell this Stump (over Wi-Fi the announce
        doesn't reach it). Over LoRa the next announce does it."""
        if self.pipe.kind == WIFI and self.hello_v2:
            return self.greet(force=True)       # /hello again, with the new name
        if self.pipe.kind == WIFI and self.hello is not None and name:
            self.greeting_nick = f"/nick {name}"
            self.pipe.send(self.greeting_nick, control=True)

    def _fold_renamed(self, renamed):
        """"renamed": {"old": "new"} (the last 30 minutes): someone changed nick (or a LoRa
        contact announced a new name). Their private conversation follows the new name,
        and so does a block. Our own rename is the poll's "nick"."""
        for old, new in list(renamed.items())[:50]:
            old, new = str(old).lstrip("~"), str(new).lstrip("~")
            if not old or not new or old == new or (old, new) in self.folded:
                continue
            self.folded.add((old, new))
            keys = self.core.same_stump(self.key)
            self.store.rename_dm_nick(keys, old, new)
            sid = self.core.stump_id(self.key)
            if old.lower() in self.store.stump_blocked(sid):
                self.store.block_stump_nick(sid, new)

    def auth_timed_out(self):
        """A verification nobody answered (out of reach): say so instead of waiting forever."""
        with self.lock:
            if self.auth and self.auth.busy and time.time() - self.auth.started > stump.AUTH_WINDOW_S + 30:
                self.auth = None
                self._verify_set("failed", "no answer from the Stump" + (" over LoRa" if self.pipe.kind == MESH else ""))
                if self.auth_quiet:             # our own try on connecting: no news is no failure
                    self._save(auth=self.auth_before or "none", auth_detail="")
                else:
                    self._save(auth="failed", auth_detail="no answer from the node")

    def my_nick(self):
        if self.nick:
            return self.nick
        if self.pipe.kind == MESH:
            return stump.clean_nick(self.core.settings["display_name"])
        return None

    @_while_open
    def on_lxmf_failed(self, msg_id):
        """The LXMF message carrying a DM never reached the node."""
        for dm in self.store.pending_dms(self.key):
            if dm["msg_id"] == msg_id:
                self.store.update_dm(dm["id"], state="failed", reason="did not reach the node")

    # ------------------------------------------------------------ incoming: mesh
    @_while_open
    def on_mesh_content(self, content, audio=None, title=None, verified=True):
        """`verified`: the message is signed by this Stump (who someone is, it must be)."""
        self.set_online(True)
        self.heard_us_at = time.time()      # sealed for us, and it got here: the Stump has our key and our route
        # Each pushed batch names its room in the LXMF title (#lxmf, #main); a batch of
        # DMs or replies has none. Lines queued just before a /join keep their own room.
        t = (title or "").strip()
        self.batch_room = t[1:] if t.startswith("#") and len(t) > 1 else None
        try:
            self._handle_batch(content, audio, verified)
        finally:
            self.batch_room = None

    def _handle_batch(self, content, audio, verified=True):
        lines = stump.parse_message(content)
        if lines and lines[-1]["kind"] == "key_of" and self.batch_room is None \
                and all(p["kind"] == "moved" for p in lines[:-1]):
            # Who someone is: only from the Stump itself (signed), and alone in its message. Up to
            # beta.161 it comes behind "→ #room" when our question put us back in a room.
            for p in lines[:-1]:
                self._handle(p)
            if verified:
                self._key_answer(lines[-1])
            return
        if self._sync_answer(lines, verified):
            return
        rooms = [p for p in lines if p["kind"] == "people"]
        if self.batch_room is None and audio is None and not rooms and self._board_answer(content):
            return                          # the answer to our /board or /post
        if rooms:
            self._people_answer([p for p in lines if p["kind"].startswith("people")])
        for parsed in lines:
            if parsed["kind"] in ("people", "people_more") or parsed["kind"].startswith("sync"):
                continue
            if parsed["kind"] == "dm":
                self._handle_dm(parsed["author"], parsed["text"], audio=audio)
            else:
                self._handle(parsed)

    # ------------------------------------------------------------ incoming: wifi
    @_while_open
    def on_http_poll(self, data, asked=None):
        self.polled_at = time.time()
        self.set_online(True)
        if self.on_boot(data.get("boot")):
            data["messages"] = data["dms"] = []     # cut at a number from before: all of them come again
        if "held" in data:
            self._still_held(data["held"] or {}, asked or time.time())
        if data.get("hello") == "required":
            # Nothing to read until we've said who we are (no messages, people or rooms in this
            # answer): keep what we show, and greet. Not a sign of anything wrong.
            if self.hello == "done":
                self._poll_from_zero()      # it knew us and no longer does: it restarted
            self.hello_needed()
            return
        if data.get("hello") == "done":
            self._hello_done()
        elif data.get("hello") is None:
            self._hello_not_asked()
        if self.pipe.kind == WIFI and data.get("e2e") is False:
            # The Stump has no sealing key for us: a first try that missed, or it restarted and
            # forgot. The poll is the source of truth, so re-register until it sticks (the guard in
            # register_key_soon keeps this to one attempt at a time, not one per 2 s poll).
            self.e2e_registered = False
            self.register_key_soon()
        elif self.pipe.kind == WIFI and data.get("e2e") is True:
            self.e2e_registered = True
        fields = {}
        if data.get("room") and data["room"] != self.room:
            self.room = data["room"]
            fields["room"] = self.room
        if data.get("nick"):
            self.nick = data["nick"]
            fields["nick"] = self.nick
        fields["topic"] = data.get("topic") or ""
        rule = stump.voice_rule(data.get("voice_lora"))
        if rule and rule != self.core.voice_rule(self.key):
            self.core.set_voice_rule(self.key, rule)
        hw = data.get("hw")
        if isinstance(hw, dict) and hw.get("state") in ("none", "online", "connecting", "error"):
            self.hw = {"state": hw["state"], "title": str(hw.get("title") or "")[:300]}
        node_info = data.get("node")
        if isinstance(node_info, dict) and node_info.get("name"):
            fields["name"] = str(node_info["name"])[:64]     # the node's own name, as on LoRa
        if isinstance(node_info, dict) and _is_hash(node_info.get("lxmf")):
            fields["lxmf"] = node_info["lxmf"].lower()        # matches this node's LoRa entry
            if fields["lxmf"] != (self.store.stump_node(self.key) or {}).get("lxmf"):
                # The same Stump at a new address (a router hands out another one): this
                # entry replaces the old one, which would only ever be offline now.
                self.core.retire_old_wifi(fields["lxmf"], keep=self.key)
        node = self.store.stump_node(self.key) or {}
        known = {r["name"]: r for r in node.get("rooms", [])}
        fields["rooms"] = [known.get(n, {"name": n}) for n in data.get("rooms") or []]
        self.local_users = data.get("users") or []
        fields["users"] = self._room_people(self.local_users)
        fields["stumps"] = data.get("stumps") or []
        if isinstance(data.get("people"), list):        # [nick, room, away]: the whole Stump, and the others'
            self.who = {"state": "ok", "at": time.time(), "all": True, "people": [
                [str(x[0]), str(x[1] or ""), int(bool(x[2]))] for x in data["people"]
                if isinstance(x, (list, tuple)) and len(x) >= 3]}
        self._save(**fields)
        self._names_for_room()
        renamed = data.get("renamed")
        if isinstance(renamed, dict):
            self._fold_renamed(renamed)
        if not self.auto_auth_tried and data.get("hello") is None:      # a Stump from before the greeting
            # One phone on Wi-Fi and LoRa is one person on the Stump only once it proves its
            # identity over Wi-Fi: so /auth as soon as we're connected, not only when asked.
            self.auto_auth_tried = True
            if data.get("boot"):
                self.greet()                    # it has /hello (beta.155 and later), asked for or not: our name too
            elif (self.store.stump_node(self.key) or {}).get("auth") != "waiting":
                self.start_auth(quiet=True)
        for m in data.get("messages") or []:
            if m.get("bot") and m.get("nick"):
                self.bots.add(str(m["nick"]))       # a bot's lines (beta.36): not a DM contact
            if self._seen(m):
                continue
            if self.echo_wait and m.get("body") == self.echo_wait["text"] and m.get("nick") == self.nick:
                self.echo_wait = None       # our line, handed back
            kind = m.get("kind", "msg")
            body = m.get("body", "")
            if kind == "system":
                p = stump.parse_line(body)
                if p["kind"] == "rename" and p["old"].lstrip("~") == self.nick:
                    self.nick = p["new"].lstrip("~")
                    self._save(nick=self.nick)
                self.store.add_line(self.key, self.room, "system", body, remote_id=m.get("id"), ts=stump.msg_time(m))
            elif kind == "dm":
                self._incoming_dm(m.get("nick", "?"), body, ts=stump.msg_time(m))
            else:
                self.store.add_line(self.key, self.room, "action" if kind == "action" else "msg", body,
                                    nick=m.get("nick"), mine=(m.get("nick") == self.nick),
                                    remote_id=m.get("id"), ts=stump.msg_time(m))
        for d in data.get("dms") or []:
            if self._seen(d):
                continue
            if d.get("to"):
                continue                    # our own copy of one we sent: this phone has it already
            audio = None
            voice = d.get("voice")
            if isinstance(voice, dict) and hasattr(self.pipe, "fetch_voice"):
                try:
                    frames = self.pipe.fetch_voice(d.get("id"))
                except Exception:
                    frames = None
                if voice.get("sealed") and frames:      # (Stump 1.0.0-beta.158) opened like a sealed text
                    self._incoming_dm(d.get("nick", "?"), e2e.as_line(frames), ts=stump.msg_time(d))
                    continue
                # Without the frames it still shows as a voice note, marked as not playable.
                audio = (int(voice.get("mode", 4)), frames) if frames else (int(voice.get("mode", 4)), None)
            self._incoming_dm(d.get("nick", "?"), d.get("body", ""), ts=stump.msg_time(d), audio=audio)

        w = self.echo_wait
        if w and time.time() - w["at"] > ECHO_AFTER_S:
            # A line of ours the Stump took, and its polls don't hand it back: we're asking
            # after a number from before it restarted (a Stump without the greeting gives no
            # other sign). Once per line.
            w["polls"] += 1
            if w["polls"] >= ECHO_POLLS:
                self.echo_wait = None
                self._poll_from_zero()

    def _seen(self, m):
        """Was this poll message stored already? By what it is (number, time, name, text), not
        its number alone: a restarted Stump uses the same numbers again for other messages."""
        k = (m.get("id"), m.get("ts"), m.get("nick"), m.get("body"))
        if k in self.seen_remote:
            return True
        self.seen_remote.add(k)
        return False

    def _poll_from_zero(self):
        if hasattr(self.pipe, "rewind"):
            self.pipe.rewind = True
            if hasattr(self.pipe, "poke"):
                self.pipe.poke()

    @_while_open
    def on_http_replies(self, replies, room, sent=None, hello=None):
        self.set_online(True)
        if hello == "done":
            self._hello_done()
        elif hello == "required":
            self.hello = "required"         # (read by AUTH-OK: is a /nick still needed?)
            self.hello_ok.clear()
        elif self.hello == "unknown" and self._replies_answer(sent):
            self._hello_not_asked()
        if sent is not None and sent == self.greeting_nick:
            self.greeting_nick = None
            if hello != "done":             # refused (the name is taken?): say so, once
                for r in replies:
                    self.store.add_line(self.key, self.room, "reply", str(r))
            return
        if room:
            self.room = room
            self._save(room=room)
            self.store.add_line(self.key, room, "system", f"→ #{room}")
        self._reply_to = sent           # over HTTP a reply names the line it answers (a ⧗ refused that one)
        try:
            for r in replies:
                for parsed in stump.parse_message(str(r)):
                    if parsed["kind"] == "moved" and room:
                        continue            # already drawn from the structured `room` field
                    self._handle(parsed)
        finally:
            self._reply_to = None
        if hasattr(self.pipe, "poke"):
            self.pipe.poke()

    @_while_open
    def on_http_error(self, text, sent=None, unsent=False):
        """The node didn't take `sent` (no answer, or an HTTP error). Only a ⧗ from the
        node means "too fast"; this is drawn as "not sent", with the reason beside it."""
        self.store.add_line(self.key, self.room, "reply", text)
        if unsent and sent and sent.lower().startswith("/auth"):
            self.auth = None
            self._save(auth="failed", auth_detail=text)
            self._verify_set("failed", text)
            return
        if unsent and sent and not sent.startswith(("/", "!")):
            self.echo_wait = None           # it never went out: nothing to wait for
            line_id = self.store.add_line(self.key, self.room, "msg", sent, nick=self.my_nick(), mine=True)
            self.store.set_line_state(line_id, "error")
            return
        if sent and sent.lower().startswith(DM_COMMANDS):
            nick = sent.split(" ", 2)[1] if len(sent.split(" ", 2)) > 1 else ""
            for dm in self.store.pending_dms(self.key):
                if dm["nick"] == nick:
                    self.store.update_dm(dm["id"], state="failed", reason=text)
                    break

    # ------------------------------------------------------------ the line protocol
    def _handle(self, p):
        k = p["kind"]
        if k.startswith("auth_"):
            return self._handle_auth(p)
        if k == "dm":
            return self._handle_dm(p["author"], p["text"])
        if k == "already":
            if p["room"]:
                self._set_room(p["room"], ours=self._joined_by_us(p["room"].lstrip("#")))
            self.join_target = None
            return self.store.add_line(self.key, self.room, "reply", p["text"])
        if k == "tier_refused":
            self.join_target = None                     # refused: we stay where we are
            return self.store.add_line(self.key, self.room, "reply", p["text"])
        if k == "unknown_command":
            desk = self.core.desk
            if desk.open(self.key, "sync") and p["text"].startswith("? /sync"):
                self.no_sync_cmd = self._release()          # (it has us in its room now, as with "I'm here")
                desk.cancel(self.key, "sync")
                return self.ask_people()
            if desk.open(self.key, "people") and p["text"].startswith("? /people"):
                self.no_people_cmd = self._release()
                desk.again(self.key, "people")
                return self._ask_who("/names")
            asking = [a for a in list(self.key_asked.values()) if a["state"] == "asking"]
            if asking and p["text"].startswith("? /key"):       # it can't say who anyone is
                for a in asking:
                    self._key_answer({"nick": a["nick"], "addr": None, "where": "-"})
                return None
            if self.auth_quiet and self.auth and self.auth.busy and "/auth" in p["text"]:
                self.auth = None                # a node without /auth: nothing to prove there
                self._verify_set("not_needed")
                return self._save(auth=self.auth_before or "none", auth_detail="")
            return self.store.add_line(self.key, self.room, "reply", p["text"])
        if k == "needs_auth":                         # not "auth_…": those are the /auth tokens
            return self._needs_auth(p["text"])
        if k == "lora_waits":
            # The Stump's radio is down: our line is kept and goes out when it's back. Say so; it
            # wasn't refused (no "not sent").
            return self.store.add_line(self.key, self.room, "reply", p["text"])
        if k == "slow":
            # ⧗ is the node saying "slow down": lines too fast (3 at once, then one every 2 s),
            # too many voice notes, plugin commands or wrong passwords. It names nothing: it
            # refused the last thing we sent, which wasn't sent (offer to resend).
            return self._slowed(p.get("text", ""))
        if k == "no_such_nick":
            nick = p["nick"].lstrip("~")
            for dm in self.store.pending_dms(self.key):
                if dm["nick"].lower() == nick.lower():
                    self.store.update_dm(dm["id"], state="failed", reason=f"no one here is called {nick}")
                    return
            return self.store.add_line(self.key, self.room, "reply", f"⊖ {nick}")
        if k == "moved":
            self.last_move_at = time.time()
            self.move_join_pending = True
            if not (self.join_target and time.time() - self.join_at < JOIN_WINDOW_S) and self.pipe.kind == MESH:
                # Not a /join of ours: the node landed us. That's the landing room, by its real
                # name on this node (#lora-mesh, #lxmf on older ones, #wifi-mesh over a chain).
                self.landing = p["room"].lstrip("#")
            ours = self._joined_by_us(p["room"].lstrip("#"))
            self.join_target = None
            self._set_room(p["room"], ours=ours)
            return self.store.add_line(self.key, self.room, "system", f"→ #{self.room}")
        if k == "room":
            self.rooms_asked_at = 0.0           # its answer is in
            if self.pipe.kind == MESH:
                self._keep_part("rooms", {"more": 0})
                self._part_in("rooms")
            node = self.store.stump_node(self.key) or {}
            rooms = {r["name"]: r for r in node.get("rooms", [])}
            rooms[p["room"]] = {"name": p["room"], "count": p["count"], "tier": p["tier"], "topic": p["topic"]}
            return self._save(rooms=sorted(rooms.values(), key=lambda r: r["name"]))
        if k == "names":
            room = p["room"].lstrip("#")
            self.names[room] = [stump.bare_nick(n) for n in p["names"]]     # "@alice" (op) is alice
            if self.who_line == "/names" and self.core.desk.open(self.key, "people"):
                self._who_answer([[n, room, 0] for n in self.names[room]], False)
                self.refresh_rooms()        # how many are in the other rooms
            asked, self.here_room = self.here_room, None
            if asked and not stump.same_room(room, self.room or ""):
                # Not where we thought (it had let us go after 5 quiet minutes): show where the
                # Stump has us, rather than a room it isn't sending us.
                self.names_asked, self.names_asked_at = room, time.time()   # (this answer is its list)
                self._set_room(room, f"the Stump has you in #{room}")
            if stump.same_room(room, self.room or ""):
                self._save(users=self._room_people(self.local_users))
            if room in self.names_quiet:                 # our own refresh: the list, not a line
                self.names_quiet.discard(room)
                return None
            return self.store.add_line(self.key, self.room, "reply", f"#{p['room']}: " + ", ".join(p["names"]))
        if k == "rename":
            if p["old"].lstrip("~") == self.my_nick():
                self.nick = p["new"].lstrip("~")
                self._save(nick=self.nick)
            return self.store.add_line(self.key, self._line_room(), "system", f"✎ {p['old']} → {p['new']}")
        if k == "topic":
            if p["room"] == self.room:
                self._save(topic=p["topic"])
            return self.store.add_line(self.key, self._line_room(), "system", f"✎ #{p['room']} {p['topic']}")
        if k in ("join", "part"):
            sym = "✓" if k == "join" else "✗"
            me = p["nick"].lstrip("~") == self.my_nick()
            if k == "join" and me and self.pipe.kind == MESH:
                if self.move_join_pending and time.time() - self.last_move_at < MOVE_WINDOW_S:
                    self.move_join_pending = False      # the "✓ me" of the move we just made
                else:
                    # We (re)joined without being moved: after going quiet the node
                    # drops mesh peers from their room, and the next message lands
                    # them in the landing room. It says only "✓ ~me", no "→ #room".
                    self.move_join_pending = False
                    # The batch's title says which room (a tiered #lxmf can land you in #main).
                    self._set_room(self.batch_room or self.landing)
            return self.store.add_line(self.key, self._line_room(), "system", f"{sym} {p['nick']}")
        if k == "action":
            return self.store.add_line(self.key, self._line_room(), "action", p["text"], nick=p["nick"])
        if k == "msg":
            text, room = p["text"], self._line_room()
            return self.store.add_line(self.key, room, "msg", text, nick=p["nick"],
                                       mine=(p["nick"] == self.nick))
        # Anything else is a sentence from the node (help, errors), in its own
        # language. If it names the room we just asked for ("tu es déjà dans
        # #lxmf"), we are in that room whatever we believed.
        text = p.get("text", "")
        if self._refused_voice(text):
            return
        if (self.join_target and time.time() - self.join_at < JOIN_WINDOW_S
                and f"#{self.join_target}" in text.lower() and "→" not in text):
            self._set_room(self.join_target)
            self.join_target = None
        return self.store.add_line(self.key, self.room, "reply", text)

    def _line_room(self):
        """Where a pushed room line belongs: the room its batch names, else where we are."""
        return self.batch_room or self.room

    # Words that appear in a node's voice-note refusals in any language: "(Opus or) Codec 2
    # expected", "must be 0.6 to 15 seconds". Any other sentence (help, a late-message
    # notice) leaves pending notes alone. (The "/msg <who>" hint can't apply: FireFly
    # always sends /msg <nick> with its notes.)
    VOICE_REFUSAL_MARKERS = ("Opus", "Codec", "0.6", "0,6")

    def _slowed(self, text):
        sent = getattr(self, "_reply_to", None)
        if sent is not None:                                    # Wi-Fi: we know exactly what was refused
            return self._refused(sent, text)
        last, self.last_sent = self.last_sent, None
        if not last or time.time() - last["at"] > SLOW_WINDOW_S:
            return self.store.add_line(self.key, self.room, "reply", text)
        if last["kind"] == "voice":
            self.voice_sent_at.pop(last["id"], None)
            self.store.update_dm(last["id"], state="failed",
                                 reason="too many voice notes too fast; wait a little and send again")
            return None
        if last["kind"] == "dm":
            self.store.update_dm(last["id"], state="failed", reason="sent too fast; wait a moment and send it again")
            return None
        if last["kind"] == "line":
            if last["id"]:                                      # over LoRa: already drawn, mark it
                self.store.set_line_state(last["id"], "failed")
            else:                                               # over Wi-Fi: it never arrives; draw it as not sent
                line_id = self.store.add_line(self.key, last.get("room") or self.room, "msg", last["text"],
                                              nick=self.my_nick(), mine=True)
                self.store.set_line_state(line_id, "failed")
            return None
        return self.store.add_line(self.key, self.room, "reply", text)      # a command: show the node's line

    def _needs_auth(self, text):
        """Hybrid (Stump 1.0.0-beta.21): the line we just sent needs a verified identity
        (a room other than #main, or a private message). Over Wi-Fi we know which line:
        it's kept, marked "verify first", and a tap sends it again once verified."""
        sent = getattr(self, "_reply_to", None)
        if sent is None or sent.startswith(("/", "!")) and not sent.lower().startswith(DM_COMMANDS):
            return self.store.add_line(self.key, self.room, "reply", text)
        if sent.lower().startswith(DM_COMMANDS):
            parts = sent.split(" ", 2)
            nick = parts[1].lstrip("~") if len(parts) > 1 else ""
            body = parts[2] if len(parts) > 2 else ""
            for dm in reversed(self.store.pending_dms(self.key)):
                if dm["nick"].lower() == nick.lower() and (dm["body"] == body or dm.get("audio_mode") is not None):
                    self.voice_sent_at.pop(dm["id"], None)
                    self.store.update_dm(dm["id"], state="failed",
                                         reason="this Stump takes private messages from verified people: tap ‘Verify me’, then send again")
                    return None
            return self.store.add_line(self.key, self.room, "reply", text)
        line_id = self.store.add_line(self.key, self.room, "msg", sent, nick=self.my_nick(), mine=True)
        self.store.set_line_state(line_id, "auth")
        return None

    def _refused(self, sent, text):
        """The node refused this exact line with ⧗: it wasn't sent."""
        if self.echo_wait and self.echo_wait["text"] == sent:
            self.echo_wait = None
        if sent.lower().startswith(DM_COMMANDS):
            parts = sent.split(" ", 2)
            nick = parts[1].lstrip("~") if len(parts) > 1 else ""
            body = parts[2] if len(parts) > 2 else ""
            for dm in reversed(self.store.pending_dms(self.key)):
                if dm["nick"].lower() == nick.lower() and dm["body"] == body:
                    voice = dm.get("audio_mode") is not None
                    if voice:
                        self.voice_sent_at.pop(dm["id"], None)
                    self.store.update_dm(dm["id"], state="failed", reason=(
                        "too many voice notes too fast; wait a little and send again" if voice
                        else "sent too fast; wait a moment and send it again"))
                    return None
            return self.store.add_line(self.key, self.room, "reply", text)
        if sent.startswith(("/", "!")):
            return self.store.add_line(self.key, self.room, "reply", text)          # a command: the node's line
        line_id = self.store.add_line(self.key, self.room, "msg", sent, nick=self.my_nick(), mine=True)
        self.store.set_line_state(line_id, "failed")
        return None

    def _slowed_voice_note(self):
        """The pending voice note a ⧗ stopped: our most recent one, if it went out in the
        last minute and after our last command (otherwise the ⧗ is about the command)."""
        now = time.time()
        recent = {i: at for i, at in self.voice_sent_at.items() if now - at <= OPUS_REFUSAL_WINDOW_S}
        notes = [dm for dm in self.store.pending_dms(self.key)
                 if dm.get("audio_mode") is not None and dm["id"] in recent]
        if not notes:
            return None
        note = max(notes, key=lambda dm: recent[dm["id"]])
        return note if recent[note["id"]] > self.last_command_at else None

    def _refused_voice(self, text):
        """A voice-note refusal right after a voice DM that's still pending: fail that note."""
        now = time.time()
        for dm_id, at in list(self.voice_sent_at.items()):
            if now - at > OPUS_REFUSAL_WINDOW_S:
                self.voice_sent_at.pop(dm_id, None)
        if not text or not any(m in text for m in self.VOICE_REFUSAL_MARKERS):
            return False
        pending = [dm for dm in self.store.pending_dms(self.key) if dm["id"] in self.voice_sent_at]
        if not pending:
            return False
        dm = pending[-1]
        self.voice_sent_at.pop(dm["id"], None)
        self.store.update_dm(dm["id"], state="failed", reason=f"the node refused it: {text}")
        return True

    def _handle_dm(self, author, text, audio=None):
        author = author.lstrip("~")
        mine = author == self.my_nick()
        match = None
        pending = self.store.pending_dms(self.key)
        for dm in pending:
            if dm["body"] == text and (mine or self.nick is None):
                match = dm
                break
        if match is None and text.startswith("♪") and (mine or self.nick is None):
            # A voice confirmation names only the length; if our rounding differs from the
            # node's, take the closest pending voice note (it never says who it went to).
            voice = [dm for dm in pending if dm.get("audio_mode") is not None]
            if voice:
                want = _seconds(text)
                match = min(voice, key=lambda dm: abs(_seconds(dm["body"]) - want))
        if match is not None:
            # The node's echo of our own DM: a recipient by that name exists, and the Stump has it.
            # Whether they got it, it doesn't say (Dec 26: three were "delivered" and never shown).
            self.store.update_dm(match["id"], state="sent")
            self.voice_sent_at.pop(match["id"], None)
            if not self.nick or self.nick != author:
                self.nick = author          # the first confirmation shows our exact nick
                self._save(nick=author)
            return
        if mine:
            return                          # a confirmation we already matched (duplicate)
        self._incoming_dm(author, text, audio=audio if text.startswith("♪") else None)

    def _thread_for_stump(self, nick):
        """A DM from the Stump itself, under any form of its name (Stump 1.0.0-beta.64): the
        thread already open with it, or its nick. None for anyone else."""
        name = (self.store.stump_node(self.key) or {}).get("name") or ""
        if not stump.is_stump_itself(nick, name):
            return None
        for t in self.store.dm_threads(self.key):
            if stump.is_stump_itself(t["nick"], name):
                return t["nick"]
        return stump.stump_nick(name) or nick

    def _incoming_dm(self, nick, text, ts=None, audio=None):
        nick = nick.lstrip("~")
        nick = self._thread_for_stump(nick) or nick     # the Stump answering: in its thread, not a new person
        sealed = e2e.is_sealed(text)
        if e2e.is_sealed(text):
            # A sealed DM: opened with our key, and signed by the key we trust for this nick, or
            # its text isn't shown. It may come over LoRa, sealed by a browser that knows our key.
            keys = self.core.same_stump(self.key)
            opened = self._unseal_from(nick, text)
            if opened is None and self.pipe.kind == WIFI and not any(self.store.stump_key(k, nick) for k in keys):
                self.ensure_peer_key(nick)
                opened = self._unseal_from(nick, text)
            if opened is None:                  # say that one came, and open it once we have their key
                if not self.core.stump_blocks(self.key, nick) and self.store.keep_sealed(
                        [self.key] + [k for k in keys if k != self.key], nick, text, ts):
                    self.core.emit({"type": "stump_dm", "node": self.key, "nick": nick, "text": "🔒 …", "sealed": True,
                                    "node_name": (self.store.stump_node(self.key) or {}).get("name")})
                return
            if opened["message_hash"] in self._seen_sealed:
                return
            self._seen_sealed.add(opened["message_hash"])
            text = opened["text"]
            if opened.get("piece"):             # part of a voice note: with the others
                if not self.core.stump_blocks(self.key, nick):
                    self.core.take_piece(opened["from_addr"], opened["piece"], opened["ts"],
                                         person={"node": self.key, "nick": nick})
                return
            if opened.get("voice"):             # its real length, not the one the Stump was told
                audio = opened["voice"]
                text = voice_label(*audio)
            if opened.get("ts"):
                ts = opened["ts"]
                if self.store.has_dm(keys, nick, text, ts):
                    return                  # shown before the app restarted, or it came by the other way
        if self.core.stump_blocks(self.key, nick):
            return                          # blocked here: dropped, no notification
        self.store.add_dm(self.key, nick, False, text, "received", unread=True, ts=ts, audio=audio, sealed=int(sealed))
        self.core.emit({"type": "stump_dm", "node": self.key, "nick": nick, "text": text,
                        "node_name": (self.store.stump_node(self.key) or {}).get("name")})

    def _handle_auth(self, p):
        with self.lock:
            sess = self.auth
            if sess is None:
                return
            reply = sess.on_line(p, self.core.identity)
        if reply:
            self.pipe.send(reply, control=True)
        if sess.state == stump.AuthSession.OK:
            self._save(auth="ok", auth_detail=sess.identity_hash or "",
                       **({"auth_boot": self.core.boots.get(self.pipe.address)} if self.pipe.kind == MESH else {}))
            self._verify_set("ok")
            if self.hello == "required":
                self._greeting_nick()           # the second half of the greeting
            if not self.auth_quiet:
                self.store.add_line(self.key, self.room, "reply", "AUTH-OK " + (sess.identity_hash or ""))
        elif sess.state == stump.AuthSession.FAILED:
            self._verify_set("failed", sess.reason or "the Stump refused FireFly's signature")
            if self.auth_quiet:
                self._save(auth=self.auth_before or "none", auth_detail="")
            else:
                self._save(auth="failed", auth_detail=sess.reason or "")
                self.store.add_line(self.key, self.room, "reply", "AUTH-FAIL " + (sess.reason or ""))


def _seconds(label):
    """5.0 from "♪ 5.0 s"; a large number if it doesn't parse."""
    try:
        return float(label.replace("♪", "").replace("s", "").strip().replace(",", "."))
    except ValueError:
        return 1e9

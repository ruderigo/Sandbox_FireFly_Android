"""SQLite storage. Thread-safe: one lock, one connection.

`version` increases on every write, so the app can refresh only when
something actually changed.

Plain LXMF lives in `peers` and `messages` (same schema as FireFly on the
handheld). Stump chat lives in its own three tables, because a Stump node is
not a conversation: it is rooms, people and private threads behind one address.
"""
import json
import sqlite3

from .audio import duration_ms as _voice_ms
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS peers (
    hash        TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,         -- lxmf | propagation | nomadnode
    name        TEXT,
    last_heard  REAL,
    hops        INTEGER,
    saved       INTEGER DEFAULT 0,
    stump       TEXT,                  -- Stump node name if it beacons as one
    stump_ver   TEXT,
    stamp_cost  INTEGER,
    extra       TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    peer        TEXT NOT NULL,
    outgoing    INTEGER NOT NULL,
    content     TEXT NOT NULL,
    title       TEXT,
    ts          REAL NOT NULL,
    state       TEXT NOT NULL,         -- pending stamping sending sent delivered stored failed received
    method      TEXT,
    lxm_hash    TEXT,
    rssi        REAL,
    snr         REAL,
    verified    INTEGER DEFAULT 1,
    attachments TEXT,
    unread      INTEGER DEFAULT 0,
    reason      TEXT,
    audio_mode  INTEGER,               -- LXMF.AM_* of a voice note, else NULL
    audio       BLOB,                  -- the encoded voice note
    audio_ms    INTEGER
);
CREATE INDEX IF NOT EXISTS messages_peer ON messages(peer, ts);
CREATE INDEX IF NOT EXISTS messages_hash ON messages(lxm_hash);

CREATE TABLE IF NOT EXISTS blocked (
    hash        TEXT PRIMARY KEY,      -- LXMF address: works without ever hearing them again
    name        TEXT,                  -- last known name, if any
    ts          REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS stump_nodes (
    key          TEXT PRIMARY KEY,     -- mesh:<lxmf hex>  or  wifi:<base url>
    transport    TEXT NOT NULL,        -- mesh | wifi
    address      TEXT NOT NULL,
    name         TEXT,
    room         TEXT,
    nick         TEXT,
    topic        TEXT,
    rooms        TEXT,                 -- JSON [{name, count, tier, topic}]
    users        TEXT,                 -- JSON [nick]
    stumps       TEXT,                 -- JSON [nick] of users that are Stump nodes
    auth         TEXT,                 -- none | waiting | ok | failed
    auth_detail  TEXT,
    online       INTEGER DEFAULT 0,
    last_seen    REAL,
    active       INTEGER DEFAULT 1,
    lxmf         TEXT,                 -- the node's LXMF address (Wi-Fi: from the poll's node field)
    auth_boot    TEXT,                 -- the Stump's boot id when it accepted our /auth (LoRa)
    release      TEXT,                 -- its full release from its beacon ("1.0.0-beta.72")
    voice_lora   TEXT                  -- voice notes over LoRa, its admin's setting: off | codec2 | opus; NULL: not said
);
CREATE TABLE IF NOT EXISTS stump_lines (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    node        TEXT NOT NULL,
    room        TEXT NOT NULL,
    kind        TEXT NOT NULL,         -- msg action system reply
    nick        TEXT,
    body        TEXT NOT NULL,
    ts          REAL NOT NULL,
    mine        INTEGER DEFAULT 0,
    msg_id      INTEGER,               -- our LXMF message carrying it (mesh), for delivery state
    remote_id   INTEGER,
    local_state TEXT                   -- 'failed' when the node refused it (⧗), whatever LXMF says
);
CREATE INDEX IF NOT EXISTS stump_lines_room ON stump_lines(node, room, id);
CREATE TABLE IF NOT EXISTS stump_blocked (  -- nicks whose private messages are dropped, per Stump
    stump       TEXT NOT NULL,         -- the Stump's LXMF address (else its entry key)
    nick        TEXT NOT NULL,         -- lower case
    ts          REAL NOT NULL,
    PRIMARY KEY (stump, nick)
);
CREATE TABLE IF NOT EXISTS stump_dms (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    node        TEXT NOT NULL,
    nick        TEXT NOT NULL,         -- the other person
    outgoing    INTEGER NOT NULL,
    body        TEXT NOT NULL,
    ts          REAL NOT NULL,
    state       TEXT NOT NULL,         -- pending delivered failed received
    reason      TEXT,
    msg_id      INTEGER,
    unread      INTEGER DEFAULT 0,
    audio_mode  INTEGER,
    audio       BLOB,
    audio_ms    INTEGER
);
CREATE INDEX IF NOT EXISTS stump_dms_thread ON stump_dms(node, nick, id);
CREATE TABLE IF NOT EXISTS stump_keys (   -- a person's sealing key at a Stump (E2E over Wi-Fi), trust-on-first-use
    node      TEXT NOT NULL,              -- the Stump's entry key
    nick      TEXT NOT NULL,              -- lower case
    pub       TEXT NOT NULL,              -- 128 hex: their Reticulum public key
    addr      TEXT NOT NULL,              -- 16 hex: lxmf.delivery address, derived from pub
    first_ts  REAL NOT NULL,              -- when first seen; the key is kept, a change is warned
    kind      TEXT,                       -- where their address is: page (one packet at a time) | app
    PRIMARY KEY (node, nick)
);
CREATE TABLE IF NOT EXISTS stump_parts ( -- what a Stump last told us over LoRa: shown at once on opening it
    node      TEXT NOT NULL,              -- the Stump's entry key
    part      TEXT NOT NULL,              -- people | rooms | board (what /sync says of it) | notices (the list asked for)
    hash      TEXT,                       -- the Stump's own hash of it (beta.163): what /sync compares
    at        REAL NOT NULL,              -- when it was so
    data      TEXT NOT NULL,
    PRIMARY KEY (node, part)
);
CREATE TABLE IF NOT EXISTS stump_greets ( -- Stumps that greet with our own code in it (beta.173): never the older way again
    stump     TEXT PRIMARY KEY,           -- its LXMF address
    since     REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS voice_pieces ( -- a voice note coming in numbered pieces over LoRa (Stump beta.158)
    peer      TEXT NOT NULL,              -- who signed it: their address ("?" after it: not checked)
    note      INTEGER NOT NULL,           -- the note's number, the same in all its pieces
    i         INTEGER NOT NULL,
    n         INTEGER NOT NULL,
    mode      INTEGER NOT NULL,
    bits      BLOB,                       -- NULL once the note is whole: a repeat is still known
    at        REAL NOT NULL,
    dm_id     INTEGER,                    -- where the note shows: a row of stump_dms,
    msg_id    INTEGER,                    -- or of messages
    PRIMARY KEY (peer, note, i)
);
"""

PIECES_KEEP_S = 4 * 24 * 3600     # a Stump sends a piece with no receipt again for up to 3 days

ROOM_LOG_KEEP = 400   # per room; the node itself keeps only 60


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        for table in ("messages", "stump_dms"):                # databases from older versions
            cols = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
            for col, kind in (("audio_mode", "INTEGER"), ("audio", "BLOB"), ("audio_ms", "INTEGER")):
                if col not in cols:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
        if "sealed" not in {r[1] for r in self.db.execute("PRAGMA table_info(stump_dms)")}:
            self.db.execute("ALTER TABLE stump_dms ADD COLUMN sealed INTEGER")     # received: 1 sealed, 0 not
        if "kind" not in {r[1] for r in self.db.execute("PRAGMA table_info(stump_keys)")}:
            self.db.execute("ALTER TABLE stump_keys ADD COLUMN kind TEXT")
        # Still waiting when the app last stopped: nobody is left to hear a confirmation.
        self.db.execute("UPDATE stump_dms SET state='unconfirmed' WHERE outgoing=1 AND state IN ('pending', 'sending')")
        if "lxmf" not in {r[1] for r in self.db.execute("PRAGMA table_info(stump_nodes)")}:
            self.db.execute("ALTER TABLE stump_nodes ADD COLUMN lxmf TEXT")
        for col in ("auth_boot", "release", "voice_lora"):
            if col not in {r[1] for r in self.db.execute("PRAGMA table_info(stump_nodes)")}:
                self.db.execute(f"ALTER TABLE stump_nodes ADD COLUMN {col} TEXT")
        if "local_state" not in {r[1] for r in self.db.execute("PRAGMA table_info(stump_lines)")}:
            self.db.execute("ALTER TABLE stump_lines ADD COLUMN local_state TEXT")
        self.db.commit()
        self.version = 0

    def _write(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            self.version += 1
            return cur

    def _read(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # ---------------------------------------------------------------- peers
    def upsert_peer(self, hash_hex, kind, name=None, hops=None, heard=True, **extra):
        with self.lock:
            row = self.db.execute("SELECT hash FROM peers WHERE hash=?", (hash_hex,)).fetchone()
            now = time.time() if heard else None
            if row is None:
                self._write("INSERT INTO peers(hash, kind, name, last_heard, hops) VALUES (?,?,?,?,?)",
                            (hash_hex, kind, name, now, hops))
                self._new_peers = getattr(self, "_new_peers", 0) + 1
                if self._new_peers % 25 == 0:
                    self.prune_heard_only()
            else:
                sets, args = [], []
                if name:
                    sets.append("name=?"); args.append(name)
                if hops is not None:
                    sets.append("hops=?"); args.append(hops)
                if now:
                    sets.append("last_heard=?"); args.append(now)
                if sets:
                    self._write(f"UPDATE peers SET {', '.join(sets)} WHERE hash=?", (*args, hash_hex))
            for k, v in extra.items():
                if k in ("stump", "stump_ver", "stamp_cost", "saved", "extra"):
                    self._write(f"UPDATE peers SET {k}=? WHERE hash=?", (v, hash_hex))

    def prune_heard_only(self, keep=None):
        """Contacts only ever heard (Nov 17, flooding cap): an LXMF address never written to or
        from, not saved, not a Stump, not a Stump node's address, not blocked. Only the `keep`
        most recently heard stay (PEERS_HEARD_MAX); the others go. -> how many went."""
        if keep is None:
            from .core import PEERS_HEARD_MAX as keep
        with self.lock:
            rows = self.db.execute(
                """SELECT hash FROM peers p
                   WHERE kind='lxmf' AND COALESCE(saved, 0)=0 AND stump IS NULL
                     AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.peer=p.hash)
                     AND NOT EXISTS (SELECT 1 FROM stump_nodes s WHERE s.lxmf=p.hash OR s.address=p.hash)
                   ORDER BY COALESCE(last_heard, 0) DESC""").fetchall()
            gone = [r[0] for r in rows[keep:]]
            blocked = set()
            try:
                blocked = {r[0] for r in self.db.execute("SELECT hash FROM blocked")}
            except Exception:
                pass
            gone = [h for h in gone if h not in blocked]
            for h in gone:
                self._write("DELETE FROM peers WHERE hash=?", (h,))
            return len(gone)

    def peer(self, hash_hex):
        rows = self._read("SELECT * FROM peers WHERE hash=?", (hash_hex,))
        return rows[0] if rows else None

    def peers(self, kind="lxmf"):
        return self._read("SELECT * FROM peers WHERE kind=? ORDER BY saved DESC, last_heard DESC", (kind,))

    def delete_peer(self, hash_hex):
        self._write("DELETE FROM peers WHERE hash=?", (hash_hex,))

    # ---------------------------------------------------------------- messages
    def add_message(self, peer, outgoing, content, state, ts=None, title="", method=None, lxm_hash=None,
                    rssi=None, snr=None, verified=True, attachments=None, unread=False, audio=None):
        audio_mode, audio_bytes = (audio if audio else (None, None))
        cur = self._write(
            "INSERT INTO messages(peer, outgoing, content, title, ts, state, method, lxm_hash, rssi, snr,"
            " verified, attachments, unread, audio_mode, audio, audio_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (peer, 1 if outgoing else 0, content, title, ts or time.time(), state, method, lxm_hash,
             rssi, snr, 1 if verified else 0, attachments, 1 if unread else 0,
             audio_mode, sqlite3.Binary(audio_bytes) if audio_bytes is not None else None,
             _voice_ms(audio_mode, audio_bytes)))
        return cur.lastrowid

    def has_message(self, lxm_hash):
        return bool(self._read("SELECT 1 FROM messages WHERE lxm_hash=?", (lxm_hash,)))

    def update_message(self, msg_id, **fields):
        allowed = {"state", "method", "lxm_hash", "reason"}
        sets = [(k, v) for k, v in fields.items() if k in allowed]
        if sets:
            self._write(f"UPDATE messages SET {', '.join(k + '=?' for k, _ in sets)} WHERE id=?",
                        (*[v for _, v in sets], msg_id))

    def message(self, msg_id):
        rows = self._read("SELECT id, peer, outgoing, content, state, method, reason, audio_mode FROM messages WHERE id=?",
                          (msg_id,))
        return rows[0] if rows else None

    def messages(self, peer, limit=300):
        """Without the audio bytes (they're fetched one note at a time, to play)."""
        rows = self._read("""SELECT id, peer, outgoing, content, title, ts, state, method, lxm_hash, rssi, snr,
                                    verified, attachments, unread, reason, audio_mode, length(audio) AS audio_len,
                                    audio_ms
                             FROM messages WHERE peer=? ORDER BY ts DESC, id DESC LIMIT ?""", (peer, limit))
        return rows[::-1]

    def message_audio(self, msg_id):
        with self.lock:
            row = self.db.execute("SELECT audio_mode, audio FROM messages WHERE id=?", (msg_id,)).fetchone()
        return (row[0], bytes(row[1])) if row and row[1] is not None else (None, None)

    def mark_read(self, peer):
        with self.lock:
            if self.db.execute("SELECT 1 FROM messages WHERE peer=? AND unread=1", (peer,)).fetchone():
                self._write("UPDATE messages SET unread=0 WHERE peer=?", (peer,))

    def conversations(self):
        """Plain LXMF conversations. Stump nodes are listed separately (stump_nodes)."""
        return self._read("""
            SELECT m.peer, m.content, m.ts, m.outgoing, m.state, m.audio_mode,
                   (SELECT COUNT(*) FROM messages u WHERE u.peer=m.peer AND u.unread=1) AS unread,
                   p.name, p.hops
            FROM messages m LEFT JOIN peers p ON p.hash=m.peer
            WHERE m.id = (SELECT id FROM messages x WHERE x.peer=m.peer ORDER BY ts DESC, id DESC LIMIT 1)
              AND (p.stump IS NULL OR p.stump = '')
            ORDER BY m.ts DESC""")

    def delete_conversation(self, peer):
        """The whole conversation: every message, and the contact itself (name, saved,
        last heard). They can still write, and reappear in "heard" if they announce."""
        with self.lock:
            self.db.execute("UPDATE voice_pieces SET bits=NULL WHERE msg_id IN (SELECT id FROM messages WHERE peer=?)", (peer,))
            self.db.execute("DELETE FROM messages WHERE peer=?", (peer,))
            self.db.execute("DELETE FROM peers WHERE hash=? AND kind='lxmf'", (peer,))
            self.db.commit()
            self.version += 1

    def delete_stump(self, key, address=None):
        """Everything about a Stump on this phone: rooms, DMs, the node itself; for a mesh
        node also its raw LXMF traffic and what we knew of it as a peer."""
        with self.lock:
            self.db.execute("DELETE FROM stump_lines WHERE node=?", (key,))
            self.db.execute("UPDATE voice_pieces SET bits=NULL WHERE dm_id IN (SELECT id FROM stump_dms WHERE node=?)", (key,))
            self.db.execute("DELETE FROM stump_dms WHERE node=?", (key,))
            self.db.execute("DELETE FROM stump_parts WHERE node=?", (key,))
            self.db.execute("DELETE FROM stump_nodes WHERE key=?", (key,))
            if address and key.startswith("mesh:"):
                self.db.execute("DELETE FROM messages WHERE peer=?", (address,))
                self.db.execute("DELETE FROM peers WHERE hash=?", (address,))
            self.db.commit()
            self.version += 1

    # ---------------------------------------------------------------- blocked people
    def block(self, hash_hex, name=None):
        self._write("INSERT OR REPLACE INTO blocked(hash, name, ts) VALUES (?,?,?)", (hash_hex, name, time.time()))

    def unblock(self, hash_hex):
        self._write("DELETE FROM blocked WHERE hash=?", (hash_hex,))

    def blocked(self):
        return self._read("SELECT * FROM blocked ORDER BY ts DESC")

    def hidden_stump_count(self):
        return self._read("SELECT COUNT(*) AS n FROM stump_nodes WHERE active=0")[0]["n"]

    def restore_hidden_stumps(self):
        self._write("UPDATE stump_nodes SET active=1 WHERE active=0")

    def pending_outgoing(self):
        return self._read("SELECT id FROM messages WHERE outgoing=1 AND state IN ('pending','stamping','sending')")

    # ---------------------------------------------------------------- stump nodes
    def upsert_stump_node(self, key, transport, address, **fields):
        allowed = {"name", "room", "nick", "topic", "rooms", "users", "stumps", "auth", "auth_detail",
                   "online", "last_seen", "active", "lxmf", "auth_boot", "release", "voice_lora"}
        with self.lock:
            if not self.db.execute("SELECT 1 FROM stump_nodes WHERE key=?", (key,)).fetchone():
                self._write("INSERT INTO stump_nodes(key, transport, address, auth) VALUES (?,?,?,'none')",
                            (key, transport, address))
            sets = []
            for k, v in fields.items():
                if k not in allowed:
                    continue
                if k in ("rooms", "users", "stumps") and not isinstance(v, str):
                    v = json.dumps(v, ensure_ascii=False)
                sets.append((k, v))
            if sets:
                cur = self.db.execute("SELECT " + ", ".join(k for k, _ in sets) + " FROM stump_nodes WHERE key=?",
                                      (key,)).fetchone()
                changed = [(k, v) for (k, v), old in zip(sets, cur) if old != v]
                if changed:
                    self._write(f"UPDATE stump_nodes SET {', '.join(k + '=?' for k, _ in changed)} WHERE key=?",
                                (*[v for _, v in changed], key))

    def rekey_stump(self, old, new, new_address):
        """The same Stump at a new address: its rooms and DMs move to `new`. If `new`
        already exists, the old row goes (a verified status carries over)."""
        with self.lock:
            # Lines both entries fetched from the Stump (same id and time) are kept once.
            self.db.execute("""DELETE FROM stump_lines WHERE node=? AND remote_id IS NOT NULL AND EXISTS
                (SELECT 1 FROM stump_lines n WHERE n.node=? AND n.remote_id=stump_lines.remote_id
                 AND n.ts=stump_lines.ts)""", (old, new))
            self.db.execute("UPDATE stump_lines SET node=? WHERE node=?", (new, old))
            self.db.execute("UPDATE stump_dms SET node=? WHERE node=?", (new, old))
            # The keys we trust there follow it too: the oldest one seen for a person stays.
            self.db.execute("UPDATE OR REPLACE stump_keys SET node=? WHERE node=?", (new, old))
            if self.db.execute("SELECT 1 FROM stump_nodes WHERE key=?", (new,)).fetchone():
                o = self.db.execute("SELECT auth, auth_detail, room, nick FROM stump_nodes WHERE key=?", (old,)).fetchone()
                if o and o[0] == "ok":
                    self.db.execute("UPDATE stump_nodes SET auth='ok', auth_detail=? WHERE key=? AND auth!='ok'",
                                    (o[1], new))
                self.db.execute("DELETE FROM stump_nodes WHERE key=?", (old,))
            else:
                self.db.execute("UPDATE stump_nodes SET key=?, address=?, active=1 WHERE key=?", (new, new_address, old))
            self.db.commit()
            self.version += 1

    def stump_node(self, key):
        rows = self._read("SELECT * FROM stump_nodes WHERE key=?", (key,))
        return _decode_node(rows[0]) if rows else None

    # ---------------------------------------------------------------- sealing keys (E2E, trust-on-first-use)
    def stump_key(self, node, nick):
        rows = self._read("SELECT * FROM stump_keys WHERE node=? AND nick=?", (node, (nick or "").lower()))
        return rows[0] if rows else None

    def greets_with_code(self, lxmf):
        """Has this Stump (its LXMF address) ever answered /hello with our own code in it?"""
        return bool(lxmf) and bool(self._read("SELECT 1 FROM stump_greets WHERE stump=?", (lxmf.lower(),)))

    def set_greets_with_code(self, lxmf):
        if not self.greets_with_code(lxmf):
            self._write("INSERT OR IGNORE INTO stump_greets(stump, since) VALUES (?,?)", (lxmf.lower(), time.time()))

    def remember_stump_key(self, node, nick, pub, addr):
        """First key seen for a person is kept; a later, different key is reported, not silently
        taken (Signal-style). -> ("new"|"same"|"changed", the key we hold now)."""
        nick = (nick or "").lower()
        row = self.stump_key(node, nick)
        if row is None:
            self._write("INSERT OR IGNORE INTO stump_keys(node, nick, pub, addr, first_ts) VALUES (?,?,?,?,?)",
                        (node, nick, pub, addr, time.time()))
            row = self.stump_key(node, nick)    # (two at once: the first one's stays)
            if row["pub"] == pub:
                return "new", pub
        if row["pub"] == pub:
            return "same", pub
        return "changed", row["pub"]

    def replace_stump_key(self, node, nick, pub, addr):
        """Accept a changed key after the person has seen the warning."""
        self._write("UPDATE stump_keys SET pub=?, addr=?, first_ts=?, kind=NULL WHERE node=? AND nick=?",
                    (pub, addr, time.time(), node, (nick or "").lower()))

    def set_key_kind(self, node, nick, kind):
        row = self.stump_key(node, nick)
        if row and kind and row["kind"] != kind:
            self._write("UPDATE stump_keys SET kind=? WHERE node=? AND nick=?", (kind, node, nick.lower()))

    def keep_part(self, node, part, hash, at, data):
        self._write("INSERT OR REPLACE INTO stump_parts(node, part, hash, at, data) VALUES (?,?,?,?,?)",
                    (node, part, hash, at, json.dumps(data, ensure_ascii=False)))

    def parts(self, node):
        """-> {part: {hash, at, data}}: what this Stump last told us over LoRa."""
        out = {}
        for r in self._read("SELECT part, hash, at, data FROM stump_parts WHERE node=?", (node,)):
            try:
                out[r["part"]] = {"hash": r["hash"], "at": r["at"], "data": json.loads(r["data"])}
            except ValueError:
                pass
        return out

    def last_signal(self, peer):
        """RSSI/SNR of the last packet received from this peer over a radio, if any."""
        rows = self._read("SELECT rssi, snr, ts FROM messages WHERE peer=? AND outgoing=0 AND snr IS NOT NULL"
                          " ORDER BY ts DESC LIMIT 1", (peer,))
        return dict(rows[0]) if rows else None

    def stump_nodes(self):
        rows = self._read("""
            SELECT n.*,
                   (SELECT COUNT(*) FROM stump_dms d WHERE d.node=n.key AND d.unread=1) AS unread_dms
            FROM stump_nodes n WHERE n.active=1 ORDER BY n.last_seen DESC""")
        return [_decode_node(r) for r in rows]

    # ---------------------------------------------------------------- stump room log
    def repair_unknown_stump_times(self):
        """Stump lines and DMs stored with a time before 2020 (an ESP32 Stump's 2000-epoch clock,
        shown as 1996, until Stump beta.88; a board that doesn't know the time): put each back
        just after the one stored before it, in the order they arrived. Nov 22; runs at each
        start, does nothing once none are left. -> how many were put back."""
        from .stump import STUMP_TS_KNOWN_SINCE
        fixed = 0
        with self.lock:
            for table, by in (("stump_lines", "node, room"), ("stump_dms", "node, nick")):
                bad = self.db.execute(f"SELECT COUNT(*) FROM {table} WHERE ts < ?", (STUMP_TS_KNOWN_SINCE,)).fetchone()[0]
                if not bad:
                    continue
                last = {}
                for row in self.db.execute(f"SELECT id, ts, {by} FROM {table} ORDER BY id").fetchall():
                    group = tuple(row[2:])
                    before = last.get(group, 0.0)
                    if row[1] < STUMP_TS_KNOWN_SINCE:
                        new = before + 0.001 if before else row[1]
                        if new >= STUMP_TS_KNOWN_SINCE:
                            self._write(f"UPDATE {table} SET ts=? WHERE id=?", (new, row[0]))
                            fixed += 1
                            last[group] = new
                    else:
                        last[group] = max(before, row[1])
        return fixed

    def add_line(self, node, room, kind, body, nick=None, mine=False, msg_id=None, remote_id=None, ts=None):
        cur = self._write(
            "INSERT INTO stump_lines(node, room, kind, nick, body, ts, mine, msg_id, remote_id)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (node, room, kind, nick, body, ts or time.time(), 1 if mine else 0, msg_id, remote_id))
        line_id = cur.lastrowid
        if line_id % 50 == 0:
            self._write("""DELETE FROM stump_lines WHERE node=? AND room=? AND id <= (
                               SELECT id FROM stump_lines WHERE node=? AND room=?
                               ORDER BY id DESC LIMIT 1 OFFSET ?)""",
                        (node, room, node, room, ROOM_LOG_KEEP))
        return line_id

    def move_recent_own_lines(self, node, from_room, to_room, since_ts):
        with self.lock:
            if self.db.execute("SELECT 1 FROM stump_lines WHERE node=? AND room=? AND mine=1 AND ts>=?",
                               (node, from_room, since_ts)).fetchone():
                self._write("UPDATE stump_lines SET room=? WHERE node=? AND room=? AND mine=1 AND ts>=?",
                            (to_room, node, from_room, since_ts))

    def set_line_state(self, line_id, state):
        self._write("UPDATE stump_lines SET local_state=? WHERE id=?", (state, line_id))

    def rename_room(self, node, old, new):
        """A room the node now calls by another name (#lxmf -> #lora-mesh): its history follows."""
        self._write("UPDATE stump_lines SET room=? WHERE node=? AND room=?", (new, node, old))

    def lines(self, node, room, limit=200):
        rows = self._read("""
            SELECT l.*, COALESCE(l.local_state, m.state) AS state, m.reason AS reason
            FROM stump_lines l LEFT JOIN messages m ON m.id = l.msg_id
            WHERE l.node=? AND l.room=? ORDER BY l.id DESC LIMIT ?""", (node, room, limit))
        return rows[::-1]

    # ---------------------------------------------------------------- stump DMs
    def add_dm(self, node, nick, outgoing, body, state, msg_id=None, unread=False, ts=None, audio=None, sealed=None):
        audio_mode, audio_bytes = audio if audio else (None, None)
        cur = self._write(
            "INSERT INTO stump_dms(node, nick, outgoing, body, ts, state, msg_id, unread, audio_mode, audio, audio_ms,"
            " sealed) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (node, nick, 1 if outgoing else 0, body, ts or time.time(), state, msg_id, 1 if unread else 0,
             audio_mode, sqlite3.Binary(audio_bytes) if audio_bytes is not None else None,
             _voice_ms(audio_mode, audio_bytes), sealed))
        return cur.lastrowid

    def last_received_plain(self, node, nick):
        """Did their last text here come unsealed (the Stump could read it)?"""
        nodes, q = self._nodes(node)
        rows = self._read(f"SELECT sealed FROM stump_dms WHERE node IN ({q}) AND nick=? AND outgoing=0"
                          " AND audio_mode IS NULL ORDER BY id DESC LIMIT 1", (*nodes, nick))
        return bool(rows) and rows[0]["sealed"] == 0

    def stump_people(self):
        return self._read("SELECT node, nick, pub, addr, kind FROM stump_keys")

    def person_at(self, addr):
        """The Stump conversation of the person with this LXMF address: where we last wrote with
        them. -> {node, nick, pub, kind (page | app | None), at (0: no message there yet)} or None."""
        rows = self._read("SELECT k.node, k.nick AS low, k.pub, k.kind, d.nick, d.ts AS at FROM stump_keys k LEFT JOIN stump_dms d"
                          " ON d.id = (SELECT id FROM stump_dms x WHERE x.node=k.node AND LOWER(x.nick)=k.nick"
                          " ORDER BY ts DESC LIMIT 1) WHERE k.addr=? ORDER BY COALESCE(d.ts, 0) DESC, k.first_ts DESC LIMIT 1", (addr,))
        return {"node": rows[0]["node"], "nick": rows[0]["nick"] or rows[0]["low"], "pub": rows[0]["pub"],
                "kind": rows[0]["kind"], "at": rows[0]["at"] or 0} if rows else None

    def stump_address(self, addr):
        return bool(self._read("SELECT 1 FROM stump_keys WHERE addr=? LIMIT 1", (addr,)))

    def page_addresses(self):
        """The addresses of people in a browser at a Stump: they're reached there, not in Chats."""
        return {r["addr"] for r in self._read("SELECT addr FROM stump_keys WHERE kind='page'")}

    def set_verified(self, msg_id):
        self._write("UPDATE messages SET verified=1 WHERE id=?", (msg_id,))

    def drop_received(self, peer):
        self._write("DELETE FROM messages WHERE peer=? AND outgoing=0 AND verified=1", (peer,))

    def has_written_to(self, peer):
        return bool(self._read("SELECT 1 FROM messages WHERE peer=? AND outgoing=1 LIMIT 1", (peer,)))

    def messages_to_dms(self, peer, node, nick, label):
        """What's in Chats with this address goes in the Stump's conversation with that person, each
        message in its place. Not one whose signature wasn't checked, nor one with a file. `label`:
        (audio) -> what a voice note is called. -> how many."""
        with self.lock:
            rows = self.db.execute("SELECT * FROM messages WHERE peer=? AND (outgoing=1 OR verified=1)"
                                   " AND attachments IS NULL ORDER BY ts, id", (peer,)).fetchall()
            for m in rows:
                audio = (m["audio_mode"], bytes(m["audio"] or b"")) if m["audio_mode"] is not None else None
                body, state, reason = "\n".join(x for x in (m["title"], m["content"]) if x), m["state"], m["reason"]
                part = self.db.execute("SELECT note, n, COUNT(*) AS have FROM voice_pieces WHERE msg_id=? AND bits IS NOT NULL"
                                       " GROUP BY peer, note", (m["id"],)).fetchone()
                if part:                        # a voice note still coming in pieces
                    state, reason = "receiving", f"{part['have']}/{part['n']}"
                elif audio:
                    body = label(audio)
                if m["outgoing"]:
                    state = {"delivered": "delivered", "stored": "sent", "failed": "failed"}.get(state, "unconfirmed")
                elif self.has_dm(node, nick, body, m["ts"]):
                    self.db.execute("DELETE FROM messages WHERE id=?", (m["id"],))
                    continue
                dm_id = self.add_dm(node if isinstance(node, str) else node[0], nick, bool(m["outgoing"]), body, state,
                                    unread=bool(m["unread"]), ts=m["ts"], audio=audio, sealed=1)
                if reason:
                    self.update_dm(dm_id, reason=reason)
                self.db.execute("UPDATE voice_pieces SET dm_id=?, msg_id=NULL WHERE msg_id=?", (dm_id, m["id"]))
                self.db.execute("DELETE FROM messages WHERE id=?", (m["id"],))
            if rows:
                self._write("UPDATE peers SET last_heard=last_heard WHERE hash=?", (peer,))      # (commits, tells the screen)
            return len(rows)

    def last_message_at(self, peer):
        """When we last wrote with them in Chats. A message whose signature didn't check out says
        nothing about them: anyone can send one under their address."""
        rows = self._read("SELECT MAX(ts) AS t FROM messages WHERE peer=? AND (outgoing=1 OR verified=1)", (peer,))
        return (rows[0]["t"] if rows else 0) or 0

    def has_dm(self, node, nick, body, ts):
        """Is this received message stored already? (A sealed one carries its writer's exact time.)"""
        nodes, q = self._nodes(node)
        return bool(self._read(f"SELECT 1 FROM stump_dms WHERE node IN ({q}) AND nick=? AND outgoing=0"
                               " AND body=? AND ts=? LIMIT 1", (*nodes, nick, body, ts)))

    # A sealed message we can't open yet is a row in state 'sealed': the person sees that one came,
    # and `reason` keeps the sealed text, so it opens once their key is known (a restart included).
    def keep_sealed(self, node, nick, blob, ts, limit=20):
        """-> True if it's new (and there's room: at most `limit` waiting per person)."""
        waiting = self.sealed_dms(node, nick)
        if len(waiting) >= limit or any(w["reason"] == blob for w in waiting):
            return False
        self._write("INSERT INTO stump_dms(node, nick, outgoing, body, ts, state, reason, unread)"
                    " VALUES (?,?,0,'🔒 …',?,'sealed',?,1)", (self._nodes(node)[0][0], nick, ts or time.time(), blob))
        return True

    def sealed_dms(self, node, nick):
        nodes, q = self._nodes(node)
        return self._read(f"SELECT id, reason FROM stump_dms WHERE node IN ({q}) AND nick=? AND state='sealed'"
                          " ORDER BY id", (*nodes, nick))

    def open_sealed(self, dm_id, body, ts, audio=None):
        self._write("UPDATE stump_dms SET body=?, ts=?, state='received', reason=NULL, sealed=1 WHERE id=?", (body, ts, dm_id))
        if audio:
            self.set_dm_note(dm_id, body, audio, "received")

    def set_dm_note(self, dm_id, body, audio, state, reason=None):
        """The sound of a voice note that was still sealed, or is still coming in pieces."""
        self._write("UPDATE stump_dms SET body=?, audio_mode=?, audio=?, audio_ms=?, state=?, reason=? WHERE id=?",
                    (body, audio[0], sqlite3.Binary(audio[1]), _voice_ms(*audio), state, reason, dm_id))

    def set_message_note(self, msg_id, content, audio):
        self._write("UPDATE messages SET content=?, audio_mode=?, audio=?, audio_ms=? WHERE id=?",
                    (content, audio[0], sqlite3.Binary(audio[1]), _voice_ms(*audio), msg_id))

    def keep_piece(self, peer, p):
        """A piece of a voice note (e2e.sound_of). -> None if we have or had it, else {"dm_id", "msg_id":
        where the note shows (None: this is its first piece), "have", "n", "mode", "data": the sound so
        far, in order}."""
        with self.lock:
            self.db.execute("DELETE FROM voice_pieces WHERE at < ?", (time.time() - PIECES_KEEP_S,))
            rows = self.db.execute("SELECT i, n, mode, dm_id, msg_id FROM voice_pieces WHERE peer=? AND note=?",
                                   (peer, p["note"])).fetchall()
            first = rows[0] if rows else {"n": p["n"], "mode": p["mode"], "dm_id": None, "msg_id": None}
            if any(r["i"] == p["i"] for r in rows) or (first["n"], first["mode"]) != (p["n"], p["mode"]):
                return None
            self._write("INSERT INTO voice_pieces(peer, note, i, n, mode, bits, at, dm_id, msg_id) VALUES (?,?,?,?,?,?,?,?,?)",
                        (peer, p["note"], p["i"], p["n"], p["mode"], sqlite3.Binary(p["bits"]), time.time(),
                         first["dm_id"], first["msg_id"]))
            data = b"".join(bytes(r["bits"] or b"") for r in self.db.execute(
                "SELECT bits FROM voice_pieces WHERE peer=? AND note=? ORDER BY i", (peer, p["note"])))
            if len(rows) + 1 == p["n"]:
                self._write("UPDATE voice_pieces SET bits=NULL WHERE peer=? AND note=?", (peer, p["note"]))
            return {"dm_id": first["dm_id"], "msg_id": first["msg_id"], "have": len(rows) + 1, "n": p["n"],
                    "mode": p["mode"], "data": data}

    def place_piece(self, peer, note, dm_id=None, msg_id=None):
        """The row where this note shows: its next pieces go there."""
        self._write("UPDATE voice_pieces SET dm_id=?, msg_id=? WHERE peer=? AND note=?", (dm_id, msg_id, peer, note))

    def dm(self, dm_id):
        rows = self._read(f"SELECT {self._DM_COLS} FROM stump_dms WHERE id=?", (dm_id,))
        return rows[0] if rows else None

    def drop_dm(self, dm_id):
        self._write("DELETE FROM stump_dms WHERE id=?", (dm_id,))

    def dm_audio(self, dm_id):
        with self.lock:
            row = self.db.execute("SELECT audio_mode, audio FROM stump_dms WHERE id=?", (dm_id,)).fetchone()
        return (row[0], bytes(row[1])) if row and row[1] is not None else (None, None)

    def update_dm(self, dm_id, **fields):
        sets = [(k, v) for k, v in fields.items() if k in ("node", "state", "reason", "msg_id", "sealed")]
        if sets:
            self._write(f"UPDATE stump_dms SET {', '.join(k + '=?' for k, _ in sets)} WHERE id=?",
                        (*[v for _, v in sets], dm_id))

    _DM_COLS = ("id, node, nick, outgoing, body, ts, state, reason, msg_id, unread, audio_mode,"
                " length(audio) AS audio_len, audio_ms, sealed")

    def pending_dms(self, node):
        return self._read(f"SELECT {self._DM_COLS} FROM stump_dms WHERE node=? AND outgoing=1 AND state='pending'"
                          " ORDER BY id", (node,))

    # A Stump reached over LoRa and Wi-Fi is two entries (keys); its private messages are
    # one conversation per person, whichever way each one came in. `node` is a key or a list.
    @staticmethod
    def _nodes(node):
        nodes = [node] if isinstance(node, str) else list(node)
        return nodes, ",".join("?" * len(nodes))

    def dm_thread(self, node, nick, limit=300):
        nodes, q = self._nodes(node)
        rows = self._read(f"SELECT {self._DM_COLS} FROM stump_dms WHERE node IN ({q}) AND nick=? ORDER BY ts DESC, id DESC LIMIT ?",
                          (*nodes, nick, limit))
        return rows[::-1]

    def dm_threads(self, node):
        nodes, q = self._nodes(node)
        return self._read(f"""
            SELECT d.nick, d.body, d.ts, d.outgoing, d.state,
                   (SELECT COUNT(*) FROM stump_dms u WHERE u.node IN ({q}) AND u.nick=d.nick AND u.unread=1) AS unread
            FROM stump_dms d
            WHERE d.node IN ({q}) AND d.id = (SELECT id FROM stump_dms x WHERE x.node IN ({q}) AND x.nick=d.nick
                                              ORDER BY ts DESC, id DESC LIMIT 1)
            ORDER BY d.ts DESC, d.id DESC""", (*nodes, *nodes, *nodes))

    def delete_dm_thread(self, node, nick):
        """The whole private conversation with `nick` on this Stump (every entry of it)."""
        nodes, q = self._nodes(node)
        self._write(f"UPDATE voice_pieces SET bits=NULL WHERE dm_id IN (SELECT id FROM stump_dms WHERE node IN ({q})"
                    " AND nick=?)", (*nodes, nick))
        self._write(f"DELETE FROM stump_dms WHERE node IN ({q}) AND nick=?", (*nodes, nick))

    def rename_dm_nick(self, node, old, new):
        """Someone's new nick: their private conversation follows it."""
        nodes, q = self._nodes(node)
        self._write(f"UPDATE stump_dms SET nick=? WHERE node IN ({q}) AND nick=?", (new, *nodes, old))

    def block_stump_nick(self, stump, nick):
        self._write("INSERT OR REPLACE INTO stump_blocked(stump, nick, ts) VALUES (?,?,?)",
                    (stump, nick.lower(), time.time()))

    def unblock_stump_nick(self, stump, nick):
        self._write("DELETE FROM stump_blocked WHERE stump=? AND nick=?", (stump, nick.lower()))

    def stump_blocked(self, stump):
        return [r["nick"] for r in self._read("SELECT nick FROM stump_blocked WHERE stump=? ORDER BY nick", (stump,))]

    def mark_dms_read(self, node, nick):
        nodes, q = self._nodes(node)
        with self.lock:
            if self.db.execute(f"SELECT 1 FROM stump_dms WHERE node IN ({q}) AND nick=? AND unread=1",
                               (*nodes, nick)).fetchone():
                self._write(f"UPDATE stump_dms SET unread=0 WHERE node IN ({q}) AND nick=?", (*nodes, nick))

def _decode_node(row):
    for k in ("rooms", "users", "stumps"):
        try:
            row[k] = json.loads(row[k]) if row.get(k) else []
        except ValueError:
            row[k] = []
    return row

"""
End-to-end sealing for Stump Wi-Fi DMs (E2E over Wi-Fi, Dec 2026).

A private message between FireFly and a Stump's chat is sealed so the Stump
relays it without reading it. The format is LXMF's own propagated form, so
Reticulum's library does the cryptography (Team Stump's memo, 25 Dec):

    payload = msgpack([time, b"", text as UTF-8, {}])
    hashed  = to_address + from_address + payload          # 16 + 16 + N
    sig     = from.sign(hashed + SHA256(hashed))
    sealed  = "e2e1:" + base64(to_address + to.encrypt(from_address + sig + payload))

Addresses are the 16-byte lxmf.delivery destination hashes. `to.encrypt` is
RNS.Identity.encrypt (ephemeral key, no ratchet). The text is NOT ztext-packed:
browsers don't read that. RNS is imported lazily so this module loads anywhere.
"""
import base64

from .audio import CODEC2_FRAMES, MAX_VOICE_BYTES, OPUS_OGG

PREFIX = "e2e1:"
MAX_SEALED = 1900       # what a Stump takes, sealed
MAX_LORA_TEXT = 287     # UTF-8 bytes of text in one packet to a person's address (Stump beta.156)


def cut(text, limit=MAX_LORA_TEXT):
    """A text in pieces of at most `limit` UTF-8 bytes, cut at a space where there's one near."""
    out, rest = [], text.strip()
    while len(rest.encode("utf-8")) > limit:
        head = rest.encode("utf-8")[:limit].decode("utf-8", "ignore")
        space = max(head.rfind(" "), head.rfind("\n"))
        if space > len(head) // 2:
            head = head[:space]
        out.append(head.rstrip())
        rest = rest[len(head):].lstrip()
    return out + ([rest] if rest else [])


def _rns():
    import RNS
    return RNS


def _umsgpack():
    from RNS.vendor import umsgpack
    return umsgpack


def _public_identity(pub_hex):
    RNS = _rns()
    ident = RNS.Identity(create_keys=False)
    ident.load_public_key(bytes.fromhex(pub_hex))
    return ident


def _seal_raw(from_identity, to_pub_hex, to_addr_hex, from_addr_hex, content, fields, ts):
    """The sealed message as bytes: the address first, then what one LXMF packet carries."""
    RNS = _rns()
    payload = _umsgpack().packb([ts, b"", content.encode("utf-8"), fields])
    to_addr = bytes.fromhex(to_addr_hex)
    from_addr = bytes.fromhex(from_addr_hex)
    hashed = to_addr + from_addr + payload
    sig = from_identity.sign(hashed + RNS.Identity.full_hash(hashed))
    return to_addr + _public_identity(to_pub_hex).encrypt(from_addr + sig + payload)


def seal(from_identity, to_pub_hex, to_addr_hex, from_addr_hex, text, ts):
    """Seal `text` from us to the holder of `to_pub_hex`. -> "e2e1:..." string."""
    return as_line(_seal_raw(from_identity, to_pub_hex, to_addr_hex, from_addr_hex, text, {}, ts))


def as_line(raw):
    return PREFIX + base64.b64encode(raw).decode("ascii")


# ---------------------------------------------------------------- voice notes (Stump 1.0.0-beta.158)
# Whole: LXMF's audio field, [mode, sound]. Over LoRa to someone in a browser, who takes one packet
# at a time: numbered pieces, {0xFB: "vn", 0xFC: [note, i, n, mode]}. A Codec 2 piece is whole
# frames in the audio field, so it plays alone too; a piece of an Opus file goes as a fifth item.
AUDIO, CUSTOM_TYPE, CUSTOM_DATA = 0x07, 0xFB, 0xFC      # LXMF.FIELD_AUDIO, FIELD_CUSTOM_TYPE, FIELD_CUSTOM_DATA
PIECE_MAX = 303         # bytes of packed LXMF payload in one packet
MAX_PIECES = 64
MAX_PIECE_BITS = 1024   # sound in one piece we take (a link could carry more than a packet)


def seal_note(from_identity, to_pub_hex, to_addr_hex, from_addr_hex, content, fields, ts):
    """A voice note, or a piece of one (`content`, `fields` as below), sealed. -> bytes."""
    return _seal_raw(from_identity, to_pub_hex, to_addr_hex, from_addr_hex, content, fields, ts)


def note_fields(mode, bits):
    return {AUDIO: [int(mode), bytes(bits)]}


def _piece_fields(note, i, n, mode, bits):
    if mode == OPUS_OGG:
        return {CUSTOM_TYPE: "vn", CUSTOM_DATA: [note, i, n, mode, bits]}
    return {AUDIO: [mode, bits], CUSTOM_TYPE: "vn", CUSTOM_DATA: [note, i, n, mode]}


def cut_note(mode, bits, note):
    """A voice note in pieces of one packet each. `note`: a 32-bit number, the same in all of them.
    -> [(content, fields), ...]; ValueError when it takes more than MAX_PIECES."""
    mode, bits = int(mode), bytes(bits)
    note = (int(note) & 0xFFFFFFFF) | 0x10000           # (always five bytes once packed)
    pack = _umsgpack().packb
    room = PIECE_MAX + 256 - len(pack([0.5, b"", "\u266a 99/99".encode("utf-8"),
                                       _piece_fields(note, 98, 99, mode, bytes(256))]))
    room -= room % CODEC2_FRAMES.get(mode, (1, 0))[0]
    parts = [bits[at:at + room] for at in range(0, len(bits), room)]
    if len(parts) > MAX_PIECES:
        raise ValueError("too long for LoRa")
    return [(f"\u266a {i + 1}/{len(parts)}", _piece_fields(note, i, len(parts), mode, p)) for i, p in enumerate(parts)]


def where_from(fields):
    """Who writes, and from which Stump, said inside their first message (Stump 1.0.0-beta.164,
    claude/reply-label-stump-people.md): {0xFB: "at", 0xFC: [name, the Stump's address, its signature]}.
    -> (name, address in hex, signature) or None. The signature is still to be checked."""
    f = fields if isinstance(fields, dict) else {}
    d = f.get(CUSTOM_DATA)
    if f.get(CUSTOM_TYPE) not in ("at", b"at") or not isinstance(d, (list, tuple)) or len(d) < 3 \
            or not all(isinstance(x, (bytes, bytearray)) for x in d[:3]) or len(d[1]) != 16 or len(d[2]) != 64:
        return None
    try:
        name = bytes(d[0]).decode("utf-8")
    except UnicodeDecodeError:
        return None
    # A nick there is one word; "alice@Qwerty" is how another Stump calls her.
    if not name.isprintable() or not 0 < len(name) <= 60 or any(c.isspace() for c in name) or "@" in name:
        return None
    return name, bytes(d[1]).hex(), bytes(d[2])


def at_text(writer, reader, name):
    """What the Stump signs there: for this writer, this reader and this name only."""
    return f"stump-at:{writer}:{reader}:{name}".encode()


def sound_of(fields):
    """What a message's fields hold: {"voice": (mode, bytes)}, {"piece": {note, i, n, mode, bits}} or {}."""
    if not isinstance(fields, dict):
        return {}
    a, kind, c = fields.get(AUDIO), fields.get(CUSTOM_TYPE), fields.get(CUSTOM_DATA)
    voice = (a[0], bytes(a[1])) if isinstance(a, (list, tuple)) and len(a) >= 2 and type(a[0]) is int \
        and isinstance(a[1], (bytes, bytearray)) and 0 < len(a[1]) <= MAX_VOICE_BYTES else None
    if kind in ("vn", b"vn") and isinstance(c, (list, tuple)) and len(c) >= 4 and all(type(x) is int for x in c[:4]):
        note, i, n, mode = c[:4]
        bits = voice[1] if voice else bytes(c[4]) if len(c) > 4 and isinstance(c[4], (bytes, bytearray)) else b""
        if 0 <= note < 2 ** 32 and 0 <= i < n <= MAX_PIECES and 0 < len(bits) <= MAX_PIECE_BITS:
            return {"piece": {"note": note, "i": i, "n": n, "mode": mode, "bits": bits}}
    return {"voice": voice} if voice else {}


def unseal(local_identity, blob, from_pub_hex=None):
    """Open and verify a sealed DM addressed to us. -> dict, or raises ValueError. With "voice" or
    "piece" in it when it's a voice note, or part of one (sound_of).

    When `from_pub_hex` is given (the key the message came under), the signature
    is checked against it; the caller then compares `from_addr` to who the sender
    claims to be. message_hash is the LXMF message hash, stable for de-duping."""
    RNS = _rns()
    if not blob.startswith(PREFIX):
        raise ValueError("not sealed")
    raw = base64.b64decode(blob[len(PREFIX):])
    if len(raw) < 16 + 64:
        raise ValueError("too short")
    to_addr = raw[:16]
    plain = local_identity.decrypt(raw[16:])
    if not plain or len(plain) < 16 + 64:
        raise ValueError("cannot decrypt")
    from_addr = plain[:16]
    sig = plain[16:80]
    payload = plain[80:]
    hashed = to_addr + from_addr + payload
    if from_pub_hex is not None:
        if not _public_identity(from_pub_hex).validate(sig, hashed + RNS.Identity.full_hash(hashed)):
            raise ValueError("bad signature")
    parts = _umsgpack().unpackb(payload)
    content = parts[2]
    text = content.decode("utf-8") if isinstance(content, (bytes, bytearray)) else str(content)
    return {
        "ts": parts[0],
        "text": text,
        "from_addr": from_addr.hex(),
        "to_addr": to_addr.hex(),
        "message_hash": RNS.Identity.full_hash(hashed).hex(),
        "verified": from_pub_hex is not None,
        **sound_of(parts[3] if len(parts) > 3 else None),
    }


def key_proof(identity, challenge_hex):
    """Our answer to GET /rrc/key?me=1: sign the text `stump-key:` + the challenge."""
    return identity.sign(("stump-key:" + challenge_hex).encode("ascii")).hex()


def addr_for(pub_hex):
    """The lxmf.delivery address (16 bytes, hex) of the holder of this public key."""
    RNS = _rns()
    return RNS.Destination.hash(_public_identity(pub_hex), "lxmf", "delivery").hex()


def verify_key_answer(stump_pub_hex, n_hex, asked_nick, answer_nick, answer_pub_hex, sig_hex):
    """A signed /rrc/key answer (Stump option b, settled 25 Dec): the Stump signs the UTF-8 text
    `stump-key-of:<n>:<nick>:<pub>` with its identity. We build the text from OUR `n` and the
    answer's nick/pub and check it against the Stump's key (the one proven in /hello). The answer's
    nick must be the one we asked for, case-insensitive, so a signed answer about someone else can't
    pass. -> True only when the signature is good and the nick matches."""
    if (answer_nick or "").casefold() != (asked_nick or "").casefold():
        return False
    text = f"stump-key-of:{n_hex}:{answer_nick}:{answer_pub_hex}".encode("utf-8")
    try:
        return _public_identity(stump_pub_hex).validate(bytes.fromhex(sig_hex), text)
    except Exception:
        return False


def safety_code(pub_a_hex, pub_b_hex):
    """The 16-digit code shown on both screens: order the two public keys (smaller
    hex first), join the bytes, SHA-256, take the first four 2-byte pairs, each as a
    big-endian number modulo 10000, four digits. Same on both ends => nobody between."""
    RNS = _rns()
    a, b = sorted([pub_a_hex.lower(), pub_b_hex.lower()])
    digest = RNS.Identity.full_hash(bytes.fromhex(a) + bytes.fromhex(b))
    groups = ["%04d" % (((digest[2 * i] << 8) | digest[2 * i + 1]) % 10000) for i in range(4)]
    return " ".join(groups)


def is_sealed(body):
    return isinstance(body, str) and body.startswith(PREFIX)

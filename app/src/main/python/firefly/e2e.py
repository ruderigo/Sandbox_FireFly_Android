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

PREFIX = "e2e1:"
_MAX_SEALED = 1900          # the Stump's limit once sealed (memo); 400 chars typed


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


def seal(from_identity, to_pub_hex, to_addr_hex, from_addr_hex, text, ts):
    """Seal `text` from us to the holder of `to_pub_hex`. -> "e2e1:..." string."""
    RNS = _rns()
    payload = _umsgpack().packb([ts, b"", text.encode("utf-8"), {}])
    to_addr = bytes.fromhex(to_addr_hex)
    from_addr = bytes.fromhex(from_addr_hex)
    hashed = to_addr + from_addr + payload
    sig = from_identity.sign(hashed + RNS.Identity.full_hash(hashed))
    body = from_addr + sig + payload
    sealed = to_addr + _public_identity(to_pub_hex).encrypt(body)
    return PREFIX + base64.b64encode(sealed).decode("ascii")


def unseal(local_identity, blob, from_pub_hex=None):
    """Open and verify a sealed DM addressed to us. -> dict, or raises ValueError.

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
    }


def key_proof(identity, challenge_hex):
    """Our answer to GET /rrc/key?me=1: sign the text `stump-key:` + the challenge."""
    return identity.sign(("stump-key:" + challenge_hex).encode("ascii")).hex()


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

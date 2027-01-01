"""The greeting between FireFly and a Stump over Wi-Fi (/hello): what is asked, and what each side signs.

Since Stump 1.0.0-beta.173 (CLIENT_QUICKSTART, "With the app's own code"):

  GET /hello?c=<our code, new for every question>   the Stump signs its one-time code, its LXMF
                                                    address and our code ("sig2")
  POST /hello                                       we sign its one-time code and its address ("sig2")

An older Stump doesn't know `c` and answers with "sig", over its own code and address only. That is
taken from a Stump that never answered with "sig2", and never again once it has (Store.greets_with_code,
kept across restarts).
"""
import re
import secrets

OWN, OLD, NONE, BAD = "own", "old", "none", "bad"
_NONCE = re.compile(r"[0-9a-fA-F]{32}")     # a Stump's one-time code: what we sign is never its choice of words


def question():
    """-> (our code, the path to ask)"""
    c = secrets.token_hex(16)
    return c, "/hello?c=" + c


def read(d, c):
    """What an answer to question() proves. -> (how, the Stump's LXMF address, its one-time code):
    "own" signed with our code, "old" signed the older way, "none" not signed, "bad" anything else."""
    import RNS
    d = d if isinstance(d, dict) else {}
    nonce, lx = str(d.get("nonce") or ""), str(d.get("lxmf") or "").lower()
    if not _NONCE.fullmatch(nonce):
        return BAD, lx, None
    if not (d.get("pub") and (d.get("sig2") or d.get("sig"))):
        return (BAD if d.get("sig2") or d.get("sig") else NONE), lx, nonce
    how, sig, said = (OWN, d["sig2"], f"stump-hello:{nonce}:{lx}:{c}") if d.get("sig2") else (OLD, d["sig"], nonce + lx)
    try:
        them = RNS.Identity(create_keys=False)
        them.load_public_key(bytes.fromhex(d["pub"]))
        ok = them.validate(bytes.fromhex(sig), said.encode("ascii")) and \
            RNS.Destination.hash(them, "lxmf", "delivery").hex() == lx
    except Exception:
        ok = False
    return (how if ok else BAD), lx, nonce


def answer(identity, how, nonce, lx):
    """Our half, for the POST: {"pub", "sig2"} to a Stump that signed with our code, else {"pub", "sig"}."""
    pub = identity.get_public_key().hex()
    if how == OWN:
        return {"pub": pub, "sig2": identity.sign(f"app-hello:{nonce}:{lx}".encode("ascii")).hex()}
    return {"pub": pub, "sig": identity.sign(nonce.encode("ascii")).hex()}

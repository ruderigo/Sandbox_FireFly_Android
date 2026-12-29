"""E2E over Wi-Fi: the sealed DM format, against Team Stump's reference vectors.

    python3 run_e2e.py

The memo (25 Dec) gives appy/bob keys, a message bob sealed to appy, the 16-digit
safety code and appy's proof for a challenge. These keys are for tests only.
We open and verify the sealed message, round-trip our own seal, and check the code
and the proof byte-for-byte. Diagnostics print alternative derivations so a single
run reveals the right convention if a check fails.
"""
import hashlib, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
import RNS
from firefly import e2e

V = {
 "appy_private": "59980d68febd8329c5c0cdaada910d47a0b80a36d86e7a71f38cef261930fdfd82f906e9fcf3e5f0d1e4b86b6d567ffaac86e11e6a588b67c54f51cef914f2ed",
 "appy_public": "7fa54cf938a90b1886188bd8d253c279aebef9f500acc01d80633f6a03a7fa6e12ca66af9305e13c7de89e0383da17fb39863d973cfb1d260b36f5625277db2a",
 "appy_address": "2b1b37f21a39a5265dd371bb8e2533ed",
 "bob_private": "d7dd2051f3e87589aed077a0f54694fafe2e658c7e47baee1eb14a9734eaf85c0ce9cf34bc0ecd54565b1cec8f9877c9418bbb75f24f75fa8d60171d22d3d244",
 "bob_public": "a172945371c16b78d7bb53e8c812969e49301181f385dc154f7add783735aa0d7f79fba25640af18f57773416293dcaaf101aeb1f72e803d43c7a2868f7076af",
 "bob_address": "309fbb954a899b3e77384154c89ad229",
 "sealed": "e2e1:Kxs38ho5pSZd03G7jiUz7c4uthhXyft/U6tzPssKu1EYWr5jy9QlzD/BRTuKGhkZk5SoChtR32GVxaKws9dVD51oJSTL/IoRlixpxpRWngW6l7A5LXx1IOGIwQMRLcwKr7qZfHleW0vj7KcOmgUMKfER16EUiWAkeH1nA/CEFyScoLi/Y0zTgTHMy4mote2BygH0RPrLBp6BT0UyHPuaK4oMfGvx7UeT7OGSPry7Z2enqRW2P467kjceAri5dfHSjyU2IA3SC+vX6EyUNMt7XJS6Pswnnv/Sh/qaFp/kOJU=",
 "opens": "Salut appy, on se voit au parc?",
 "code": "0484 7243 6233 0732",
 "challenge": "00112233445566778899aabbccddeeff",
 "proof": "e578ed636215b3eda6158d8794b37a1c7913ee7586a735e8affc9f9c2292697d34170b8bc0ca5d696fa97072faf43d9cf242c823d9646e3a59d2bc39254e5904",
}

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({str(detail)[:400]})" if detail and not ok else ""))
    fails += 0 if ok else 1

def ident_from_private(priv_hex):
    i = RNS.Identity(create_keys=False)
    i.load_private_key(bytes.fromhex(priv_hex))
    return i

appy = ident_from_private(V["appy_private"])
bob  = ident_from_private(V["bob_private"])

# --- the keys and addresses the vectors claim ------------------------------
check("appy public key matches", appy.get_public_key().hex() == V["appy_public"], appy.get_public_key().hex())
check("bob public key matches", bob.get_public_key().hex() == V["bob_public"])
appy_addr = RNS.Destination.hash(appy, "lxmf", "delivery").hex()
check("appy lxmf.delivery address matches", appy_addr == V["appy_address"], appy_addr)
check("bob lxmf.delivery address matches",
      RNS.Destination.hash(bob, "lxmf", "delivery").hex() == V["bob_address"])

# --- open the message bob sealed to appy -----------------------------------
try:
    opened = e2e.unseal(appy, V["sealed"], from_pub_hex=V["bob_public"])
    check("sealed opens to the plaintext", opened["text"] == V["opens"], opened.get("text"))
    check("from_addr is bob", opened["from_addr"] == V["bob_address"], opened["from_addr"])
    check("to_addr is appy", opened["to_addr"] == V["appy_address"], opened["to_addr"])
    check("signature verified", opened["verified"] is True)
except Exception as e:
    check("sealed opens to the plaintext", False, repr(e))

# a wrong signer key must be rejected
try:
    e2e.unseal(appy, V["sealed"], from_pub_hex=V["appy_public"])
    check("wrong signer key rejected", False)
except ValueError:
    check("wrong signer key rejected", True)

# --- round-trip: we seal appy -> bob, bob opens it -------------------------
mine = e2e.seal(appy, V["bob_public"], V["bob_address"], V["appy_address"], "on arrive dans 5 min", 1700000000)
rt = e2e.unseal(bob, mine, from_pub_hex=V["appy_public"])
check("round-trip text", rt["text"] == "on arrive dans 5 min", rt.get("text"))
check("round-trip from_addr is appy", rt["from_addr"] == V["appy_address"])
check("round-trip verified", rt["verified"] is True)

# --- tamper: a flipped byte must not open or verify ------------------------
bad = V["sealed"][:-6] + ("A" if V["sealed"][-6] != "A" else "B") + V["sealed"][-5:]
try:
    e2e.unseal(appy, bad, from_pub_hex=V["bob_public"])
    check("tampered message rejected", False)
except ValueError:
    check("tampered message rejected", True)

# --- the 16-digit safety code ----------------------------------------------
got_code = e2e.safety_code(V["appy_public"], V["bob_public"])
check("safety code matches", got_code == V["code"], got_code)
if got_code != V["code"]:
    # diagnostics: which join/order reproduces the memo's code
    a, b = V["appy_public"], V["bob_public"]
    def code_from(digest):
        return " ".join("%04d" % (((digest[2*i] << 8 | digest[2*i+1]) % 10000)) for i in range(4))
    cands = {
        "bytes join, hex-sorted": code_from(RNS.Identity.full_hash(bytes.fromhex(min(a,b)) + bytes.fromhex(max(a,b)))),
        "bytes join, unsorted a+b": code_from(RNS.Identity.full_hash(bytes.fromhex(a) + bytes.fromhex(b))),
        "hex-string join, sorted": code_from(hashlib.sha256((min(a,b)+max(a,b)).encode()).digest()),
        "bytes join, mod via digits": None,
    }
    for k, v in cands.items():
        print(f"    code[{k}] = {v}  {'<== matches' if v == V['code'] else ''}")

# --- the key proof ----------------------------------------------------------
got_proof = e2e.key_proof(appy, V["challenge"])
check("key proof matches", got_proof == V["proof"], got_proof)
if got_proof != V["proof"]:
    ch = V["challenge"]
    alts = {
        "sign ascii 'stump-key:'+hex": appy.sign(("stump-key:" + ch).encode("ascii")).hex(),
        "sign b'stump-key:'+bytes":    appy.sign(b"stump-key:" + bytes.fromhex(ch)).hex(),
        "sign ascii hex only":         appy.sign(ch.encode("ascii")).hex(),
    }
    for k, v in alts.items():
        print(f"    proof[{k}] = {'<== matches' if v == V['proof'] else v[:32]+'...'}")

print(("ALL E2E TESTS PASSED" if fails == 0 else f"{fails} E2E TEST(S) FAILED"))
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

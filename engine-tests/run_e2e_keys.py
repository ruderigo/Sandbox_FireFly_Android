"""E2E over Wi-Fi: the key exchange and the trust-on-first-use store.

    python3 run_e2e_keys.py

After the greeting, FireFly registers its sealing key with the Stump (proof over a challenge).
When a DM opens, it asks for the other person's key with a fresh nonce, checks the Stump's
signed answer (and that the answer's nick is the one asked), derives their address from the key,
and remembers it: a first key is kept, a changed one is flagged, not switched silently. If the
Stump restarts and forgets our key (poll "e2e": false), we register again.
"""
import json, os, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
sys.path.insert(0, HERE)
import RNS
from fake_stump import FakeRRC, rns_verify, serve_http
from firefly import api, e2e

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({str(detail)[:400]})" if detail and not ok else ""))
    fails += 0 if ok else 1
def wait(cond, secs=20):
    t = time.time()
    while time.time() - t < secs:
        if cond(): return True
        time.sleep(0.2)
    return False

K = "web:127.0.0.1"
class L:
    def onEvent(self, s): pass
api.start(tempfile.mkdtemp(prefix="ff-e2e-keys-"), None, None, L())
c = api._core
api.settings_set(json.dumps({"display_name": "RodRod"}))

rrc = FakeRRC(rns_verify); rrc.hello_gate = True; rrc.enable_hello()
serve_http(47720, rrc)
key = api.stump_connect_wifi("http://127.0.0.1:47720")
our_pub = c.identity.get_public_key().hex()

# --- after the greeting, our sealing key registers (with its proof) -----------
check("greeted over /hello", wait(lambda: rrc.hello(K) == "done"))
check("our sealing key is registered, with a valid proof", wait(lambda: K in rrc.key_registered))
check("...published under our nick, and it's our key", rrc.pubkeys.get("rodrod") == our_pub, rrc.pubkeys)
check("...poll reports e2e on", wait(lambda: json.loads(api.stump_view(key)) is not None) and K in rrc.key_registered)

sess = c.sessions[key]

# --- a person's key: fetched, its signed answer checked, remembered ----------
bob = RNS.Identity(); bob_pub = bob.get_public_key().hex()
bob_addr = RNS.Destination.hash(bob, "lxmf", "delivery").hex()
rrc.pubkeys["bob"] = bob_pub
st = sess.ensure_peer_key("bob")
check("bob's key: thread is locked", st.get("state") == "locked", st)
check("...their address is derived from their key", st.get("addr") == bob_addr, st.get("addr"))
check("...the safety code is ours+theirs", st.get("code") == e2e.safety_code(our_pub, bob_pub), st.get("code"))
check("...remembered in the store", (c.store.stump_key(key, "bob") or {}).get("pub") == bob_pub)

# asking again gives the same key, still locked
st2 = sess.ensure_peer_key("bob")
check("asking again: same key, still locked", st2.get("state") == "locked" and st2.get("pub") == bob_pub, st2)

# --- a changed key is flagged, not switched silently -------------------------
bob2 = RNS.Identity(); bob2_pub = bob2.get_public_key().hex()
rrc.pubkeys["bob"] = bob2_pub
st3 = sess.ensure_peer_key("bob")
check("a different key for bob: flagged as changed", st3.get("state") == "changed", st3)
check("...the old key is still what we hold", st3.get("old_pub") == bob_pub
      and (c.store.stump_key(key, "bob") or {}).get("pub") == bob_pub, st3)

# --- a signed answer about the wrong person must not pass ---------------------
carol = RNS.Identity(); rrc.pubkeys["dave"] = carol.get_public_key().hex()
rrc.key_answer_nick = "carol"                   # the Stump answers 'dave' with a (signed) 'carol'
st4 = sess.ensure_peer_key("dave")
check("a signed answer about another nick is refused", st4.get("state") == "not_secure", st4)
check("...and dave's key is not stored", c.store.stump_key(key, "dave") is None)
rrc.key_answer_nick = None

# --- an older Stump that doesn't sign: use the key (the code is the check) ----
rrc.sign_key_answers = False
erin = RNS.Identity(); rrc.pubkeys["erin"] = erin.get_public_key().hex()
st5 = sess.ensure_peer_key("erin")
check("unsigned answer (older Stump): locked, key used", st5.get("state") == "locked"
      and st5.get("pub") == erin.get_public_key().hex(), st5)
rrc.sign_key_answers = True

# --- the Stump restarts and forgets our key: we register again ---------------
rrc.key_registered.pop(K, None)                 # as after a restart; the poll now says e2e: false
check("re-registers after the Stump forgets our key", wait(lambda: K in rrc.key_registered), "e2e:false -> register")

print(("ALL E2E-KEY TESTS PASSED" if fails == 0 else f"{fails} E2E-KEY TEST(S) FAILED"))
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

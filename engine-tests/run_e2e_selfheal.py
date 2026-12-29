"""E2E over Wi-Fi: key registration recovers from a failed first attempt.

    python3 run_e2e_selfheal.py

The bench bug (25 Dec): the browser showed "not secure" for FireFly and the phone sat on the
hourglass -- the Stump had no sealing key for us. The wire contract matched the real beta.152
Stump exactly (GET /rrc/key?me=1 -> challenge, POST "<pub> <sig>", poll "e2e": has_key). What
failed was recovery: the old poll gate only re-registered when we thought we'd already succeeded
(`e2e is False and self.e2e_registered`), so a single transient miss on the FIRST attempt left the
thread stuck forever. The Stump's poll "e2e" flag is the source of truth, so we now re-register
whenever it reports false, guarded so attempts don't pile up. This test forces the first attempt
to fail and proves the key still ends up registered.
"""
import json, os, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
sys.path.insert(0, HERE)
import RNS
from fake_stump import FakeRRC, rns_verify, serve_http
from firefly import api

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({str(detail)[:400]})" if detail and not ok else ""))
    fails += 0 if ok else 1
def wait(cond, secs=25):
    t = time.time()
    while time.time() - t < secs:
        if cond(): return True
        time.sleep(0.2)
    return False

K = "web:127.0.0.1"
class L:
    def onEvent(self, s): pass
api.start(tempfile.mkdtemp(prefix="ff-e2e-heal-"), None, None, L())
c = api._core
api.settings_set(json.dumps({"display_name": "RodRod"}))

rrc = FakeRRC(rns_verify); rrc.hello_gate = True; rrc.enable_hello()
rrc.fail_next_registers = 1                         # the first POST is dropped (503), as on the bench
serve_http(47724, rrc)
key = api.stump_connect_wifi("http://127.0.0.1:47724")
our_pub = c.identity.get_public_key().hex()

# --- the greeting still completes; the first key POST is rejected -------------
check("greeted over /hello", wait(lambda: rrc.hello(K) == "done"))

# --- despite the first failure, a poll-driven retry registers the key ---------
check("sealing key registers after a failed first attempt (self-heal)",
      wait(lambda: K in rrc.key_registered), "poll e2e:false should drive a retry")
check("...published under our nick, and it's our key", rrc.pubkeys.get("rodrod") == our_pub, rrc.pubkeys)
check("...the session knows it's registered", wait(lambda: c.sessions[key].e2e_registered is True))
check("...the forced failure really was consumed", rrc.fail_next_registers == 0)
check("...the conversation says the Stump has our key",
      json.loads(api.stump_dm_e2e(key, "nobody")).get("mine") is True)

# --- a flaky retry later on also recovers (two misses in a row, then success) -
rrc.key_registered.pop(K, None)                     # the Stump forgot it (restart)
rrc.fail_next_registers = 9                          # full through a whole attempt (4 tries), and more
check("while it fails, the conversation says so and why",
      wait(lambda: (lambda s: s.get("mine") is False and "503" in s.get("mine_why", ""))(
          json.loads(api.stump_dm_e2e(key, "nobody"))), secs=40), api.stump_dm_e2e(key, "nobody"))
check("recovers even when several retries miss in a row",
      wait(lambda: K in rrc.key_registered, secs=60), "keeps retrying until the poll flag sticks")
check("...no attempt is left hanging", wait(lambda: c.sessions[key]._e2e_registering is False))
check("...and a success clears the wait between tries", c.sessions[key]._e2e_misses == 0)

print(("ALL E2E-SELFHEAL TESTS PASSED" if fails == 0 else f"{fails} E2E-SELFHEAL TEST(S) FAILED"))
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

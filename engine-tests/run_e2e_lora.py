"""Sealed texts over LoRa: straight to the person's own address (Stump 1.0.0-beta.156).

    python3 run_e2e_lora.py

Someone whose key we got over the Stump's Wi-Fi is written to directly by LXMF, sealed, in single
packets; their messages from that address land in the same conversation; "delivered" is their
receipt. Someone we have no key for, or an older Stump: through the Stump as before, not secure.
The router is caught here: no radio.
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
api.start(tempfile.mkdtemp(prefix="ff-direct-"), None, None, L())
c = api._core
api.settings_set(json.dumps({"display_name": "RodRod"}))

rrc = FakeRRC(rns_verify); rrc.hello_gate = True; rrc.enable_hello()
serve_http(47726, rrc)
key = api.stump_connect_wifi("http://127.0.0.1:47726")
check("greeted and our key registered", wait(lambda: rrc.hello(K) == "done" and K in rrc.key_registered))


from types import SimpleNamespace
from LXMF.LXMessage import LXMessage
bob = RNS.Identity(); bob_pub = bob.get_public_key().hex()
bob_addr = RNS.Destination.hash(bob, "lxmf", "delivery").hex()
rrc.pubkeys["bob"] = bob_pub
mesh = "mesh:" + rrc.node_lxmf
wait(lambda: (c.store.stump_node(key) or {}).get("lxmf") == rrc.node_lxmf)

out, answer = [], [True]                    # what leaves by LXMF; does the other side confirm?
def outbound(m):
    out.append(m)
    cb = "_LXMessage__delivery_callback" if answer[0] else "failed_callback"
    m.pack(); fn = getattr(m, cb, None)
    if fn: fn(m)
c.router.handle_outbound = outbound
c._wait_for_path = lambda h, wait=0: True
c.can_reach = lambda a: True
c._introduced.update([bob_addr, rrc.node_lxmf])
c.know_person(rrc.node_lxmf, rrc.node_ident.get_public_key().hex())     # (as from its announce)
to_bob = lambda: [m for m in out if m.destination_hash.hex() == bob_addr]
to_stump = lambda: [m.content_as_string() for m in out if m.destination_hash.hex() == rrc.node_lxmf]
def dm(i):
    return c.store._read("SELECT state, reason, body FROM stump_dms WHERE id=?", (i,))[0]
def thread(k, nick):
    return [(m["body"], m["outgoing"], m["state"]) for m in json.loads(api.stump_dm_thread(k, nick))]
def status(nick):
    return json.loads(api.stump_dm_e2e(mesh, nick))

json.loads(api.stump_dm_e2e(key, "bob"))    # opened once on the Wi-Fi: his key is known
api.settings_set(json.dumps({"stump_prefer": "lora"}))
c.session(mesh)

c.store.upsert_stump_node(mesh, "mesh", rrc.node_lxmf, release="1.0.0-beta.153")
check("an older Stump: not secure over LoRa", status("bob")["state"] == "lora", status("bob"))
api.stump_send_dm(mesh, "bob", "old way")
check("...and through it, as before", wait(lambda: any("old way" in t for t in to_stump())) and not to_bob(), to_stump())

c.store.upsert_stump_node(mesh, "mesh", rrc.node_lxmf, release="1.0.0-beta.158")
st = status("bob")
check("beta.156 or later, his key known: locked, with the code", st["state"] == "locked" and st.get("code") and st["mine"], st)
n = len(to_stump())
i = api.stump_send_dm(mesh, "bob", "salut par radio")
check("sent to his own address, delivered on his receipt", wait(lambda: dm(i)["state"] == "delivered"), dm(i))
m = to_bob()[-1]
check("...one packet, no link, the text as it is", m.method == LXMessage.OPPORTUNISTIC and m.content == b"salut par radio", m.method)
check("...and nothing through the Stump", len(to_stump()) == n, to_stump())

n = len(to_bob()); long = " ".join(f"mot{x}" for x in range(90))
i = api.stump_send_dm(mesh, "bob", long)
check("a long text: delivered", wait(lambda: dm(i)["state"] == "delivered"), dm(i))
parts = [m.content.decode() for m in to_bob()[n:]]
check("...in pieces of one packet each, nothing lost", len(parts) > 1 and " ".join(parts) == long
      and all(m.method == LXMessage.OPPORTUNISTIC for m in to_bob()[n:]), parts)

answer[0] = False; n = len(to_stump())
i = api.stump_send_dm(mesh, "bob", "no one there")
check("no receipt: says so", wait(lambda: dm(i)["state"] == "unconfirmed"), dm(i))
check("...and never goes the unsealed way instead", len(to_stump()) == n, to_stump())
answer[0] = True

def direct(addr, text, ts=None, valid=True):
    c._on_message(SimpleNamespace(source_hash=bytes.fromhex(addr), hash=os.urandom(32), content=text.encode(), title=b"",
        title_as_string=lambda: "", fields={}, signature_validated=valid, timestamp=ts or time.time(), method=LXMessage.OPPORTUNISTIC))
at = time.time()
direct(bob_addr, "réponse", at)
check("his answer lands in the same conversation", ("réponse", 0, "received") in thread(key, "bob"), thread(key, "bob"))
check("...not in Chats", not c.store.last_message_at(bob_addr))
direct(bob_addr, "réponse", at)
check("...a repeat shows once", [t[0] for t in thread(key, "bob")].count("réponse") == 1)
check("...and it's locked", status("bob")["state"] == "locked" and not status("bob")["plain"], status("bob"))
c.session(mesh).on_mesh_content("[DM] <bob>: en clair")
check("an unsealed one from him: the conversation says so", status("bob")["plain"] is True, status("bob"))

direct(bob_addr, "not signed by bob", valid=False)
check("a signature that doesn't check out isn't filed as bob's", "not signed by bob" not in [t[0] for t in thread(key, "bob")])

stranger = RNS.Identity(); saddr = RNS.Destination.hash(stranger, "lxmf", "delivery").hex()
c.store.upsert_peer(saddr, "lxmf", name="carol", heard=True)
check("someone announced as carol, no key from the Stump: not secure", status("carol")["state"] == "lora", status("carol"))
api.stump_send_dm(mesh, "carol", "hi carol")
check("...and nothing goes to that address", wait(lambda: any("hi carol" in t for t in to_stump()))
      and not any(m.destination_hash.hex() == saddr for m in out))
check("cut: accents and long words stay whole", "".join(e2e.cut("é" * 400)) == "é" * 400 and e2e.cut("") == [])

print("ALL E2E-LORA TESTS PASSED" if fails == 0 else f"{fails} E2E-LORA TEST(S) FAILED")
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

"""A Stump restarted while FireFly is open, over its Wi-Fi (Nov 30).

    python3 engine-tests/run_stump_restart.py

Reported with a Stump flashed to a new build while FireFly ran: typed lines no longer showed
in the room on Android (the Stump's page and a handheld showed them), while /whoami and /names
were answered. Quit and reopen fixed it.

A Stump numbers its messages from 1 again when it restarts. FireFly asked its poll for
"everything after N" with the N of before, so nothing came back until the Stump's numbers
passed it; and the low numbers it did see later counted as already shown. Command answers come
in the reply to the command, not the poll: they kept working.

Now: a line of ours not handed back by two polls starts the poll again from 0, as does a Stump
asking for the greeting again; and "already shown" is the message itself (number, time, name,
text), not its number alone, so reading from 0 shows nothing twice.
"""
import json, os, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
sys.path.insert(0, HERE)
from fake_stump import FakeRRC, rns_verify, serve_http
from firefly import api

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

def restart(rrc):
    """What a reboot does to a Stump's chat: numbers from 1, rooms empty, everyone forgotten."""
    with rrc.lock:
        rrc.next_id = 1
        for r in rrc.rooms: rrc.rooms[r] = []
        rrc.inbox.clear(); rrc.verified.clear(); rrc.nick_chosen.clear()
        rrc.users = {"alice": {"nick": "alice", "room": "main", "mesh": False}}

class L:
    def onEvent(self, s): pass
api.start(tempfile.mkdtemp(prefix="ff-restart-"), None, None, L())
api.settings_set(json.dumps({"display_name": "Rod"}))

def scenario(port, gate, label):
    rrc = FakeRRC(rns_verify); rrc.node_lxmf = ("%02x" % (port % 256)) * 16; rrc.hello_gate = gate
    serve_http(port, rrc)
    key = api.stump_connect_wifi(f"http://127.0.0.1:{port}")
    # (not the Stump's own "welcome": it says it again after restarting, a new message)
    bodies = lambda: [l["body"] for l in json.loads(api.stump_view(key))["lines"]
                      if l["kind"] == "msg" and not l["body"].startswith("welcome guest")]
    for i in range(6):                              # a conversation: the numbers climb
        api.stump_post(key, f"before {i}"); time.sleep(2.2)
    check(f"{label}: before the restart, our lines show", wait(lambda: "before 5" in bodies()), bodies())
    n_before = len(bodies())

    restart(rrc)
    time.sleep(1)
    api.stump_post(key, "after the restart")
    check(f"{label}: the Stump has the line", wait(lambda: any(m["body"] == "after the restart" for m in rrc.rooms["main"])),
          rrc.rooms["main"])
    check(f"{label}: ...and FireFly shows it (it showed nothing until its numbers caught up)",
          wait(lambda: "after the restart" in bodies(), 25), bodies()[-3:])
    rrc._post("main", "alice", "welcome back")
    check(f"{label}: someone else's line after the restart shows too", wait(lambda: "welcome back" in bodies(), 15), bodies()[-3:])
    time.sleep(6)
    b = bodies()
    check(f"{label}: nothing shown twice", len(b) == len(set(b)) and b.count("after the restart") == 1, b)
    check(f"{label}: what was said before the restart is still there", len([x for x in b if x.startswith("before ")]) == 6, b)
    # And no rewinding in normal use: a quiet room, lines answered at once.
    api.stump_post(key, "all good now")
    check(f"{label}: the next line shows as usual", wait(lambda: "all good now" in bodies(), 10), bodies()[-3:])
    time.sleep(6)
    check(f"{label}: ...once", bodies().count("all good now") == 1 and len(bodies()) == len(set(bodies())), bodies())

scenario(47720, True, "a Stump with the greeting")
scenario(47721, False, "a Stump without it")
print("ALL PASS" if not fails else f"{fails} FAILED")
os._exit(1 if fails else 0)

"""Interfaces shown the same way on every FireFly and Stump (proposal-interface-names v2),
and the radio's default frequency from the region.

    python3 engine-tests/run_interface_names.py

Needs no radio and no network: Reticulum's own classes are asked how they print a name.
"""
import inspect, json, os, sys, tempfile
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "app", "src", "main", "python"))
import RNS
from firefly import core as coremod, region
from firefly.core import Core
from firefly.radio import _iface_name, FireFlyRNode
from firefly.settings import Settings

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    fails += 0 if ok else 1

# ------------------------------------------------------------------ the names we choose
check("the radio is named 'RNode' however it is plugged in",
      {_iface_name(p) for p in ("usb:/dev/bus/usb/001/002", "ble:AA:BB:CC:DD:EE:FF", "tcp://10.0.0.9", "auto")} == {"RNode"})

class Fake:
    """Core._attach_optional_interfaces with nothing really attached: which names it asks for."""
    def __init__(self, peers, auto=False):
        self.settings = {"auto_interface": auto, "tcp_peers": peers}
        self.asked = []
    def _attach_interface(self, name, cls, cfg): self.asked.append((name, cfg["target_host"], cfg["target_port"]))
    def _attach_local_network(self): self.asked.append(("Local network", None, None))
f = Fake(["hub.example:4242", "junk", " 10.0.0.5:4965 "], auto=True)
Core._attach_optional_interfaces(f)
check("the local network is 'Local network'; TCP links are TCP, TCP 2, counting only the usable ones",
      f.asked == [("Local network", None, None), ("TCP", "hub.example", 4242), ("TCP 2", "10.0.0.5", 4965)], f.asked)

# ------------------------------------------------------------------ what Reticulum then prints
from RNS.Interfaces.AutoInterface import AutoInterface
from RNS.Interfaces.TCPInterface import TCPClientInterface

def made(cls, **attrs):
    i = cls.__new__(cls)                 # only the name is asked for: nothing is opened
    for k, v in attrs.items():
        setattr(i, k, v)
    return i

auto = made(AutoInterface, name="Local network", online=True, rxb=10880, txb=884, peers={}, mode=0x01, parent_interface=None)
tcp = made(TCPClientInterface, name="TCP", target_ip="hub.example", target_port=4242, online=True, rxb=0, txb=0, parent_interface=None)
rnode = made(FireFlyRNode, name="RNode", online=False, rxb=0, txb=0, parent_interface=None)
check("AutoInterface[Local network]", str(auto) == "AutoInterface[Local network]", str(auto))
check("TCPInterface[TCP/host:port], the address once", str(tcp) == "TCPInterface[TCP/hub.example:4242]", str(tcp))
check("RNodeInterface[RNode]", str(rnode) == "RNodeInterface[RNode]", str(rnode))

# ------------------------------------------------------------------ the list: hidden rows, sizes, notes
class Spawned:
    def __init__(self, text): self.text, self.name, self.parent_interface, self.online, self.rxb, self.txb = text, None, None, True, 0, 0
    def __str__(self): return self.text
hidden = [Spawned(t) for t in ("AutoInterfacePeer[wlan0/fe80::1]", "LocalInterface[37428]", "TCPInterface[Client on TCP/1.2.3.4:5]",
                               "BackboneInterface[Client on x]", "WeaveInterfacePeer[x]", "I2PInterfacePeer[Connected peer to x]")]
c = type("C", (), {})(); c.iface_errors = {"TCP 2": "[Errno 111] Connection refused"}
RNS.Transport.interfaces = [auto] + hidden + [tcp, rnode]
rows = Core.interface_stats(c)
check("the rows rnstatus hides are never shown", [r["rns"] for r in rows] ==
      ["AutoInterface[Local network]", "TCPInterface[TCP/hub.example:4242]", "RNodeInterface[RNode]"], [r["rns"] for r in rows])
src = inspect.getsource(__import__("RNS.Utilities.rnstatus", fromlist=["x"]))
check("the hidden list is the installed rnstatus's", all(f'name.startswith("{p}")' in src for p in coremod._HIDDEN_ROWS))
check("sizes as rnstatus writes them, for sent and received", rows[0]["tx_text"] == "884 B" and rows[0]["rx_text"] == "10.88 KB", rows[0])
check("a row carries no error text: every row is a real interface", all("error" not in r and r["type"] != "error" for r in rows), rows)
check("notes about problems come apart from the list, one line each",
      Core.interface_notes(c) == ["TCP 2: [Errno 111] Connection refused"], Core.interface_notes(c))

# ------------------------------------------------------------------ the region default
for tz, want in (("America/Toronto", 915), ("US/Eastern", 915), ("America/Mexico_City", 915), ("Europe/Paris", 868),
                 ("Europe/London", 868), ("Atlantic/Canary", 868), ("America/Sao_Paulo", 915), ("Asia/Tokyo", 915), ("UTC", 915), ("", 915)):
    d = region.decide(timezone=tz)
    check(f"time zone {tz or '(unset)'}: {want} MHz", d["frequency"] == want * 1_000_000, d)
for tz in ("America/Sao_Paulo", "Asia/Tokyo", "Etc/UTC", "", "Europe/Moscow"):
    check(f"{tz or '(unset)'} decides nothing (915, with a note to check the local rules)", region.decide(timezone=tz)["region"] is None)
d = region.decide(country="fr", timezone="America/Toronto")
check("the phone's country comes before its time zone", d["frequency"] == 868_000_000 and d["source"] == "country" and d["from"] == "FR", d)
check("a country that decides nothing leaves it to the time zone", region.decide(country="br", timezone="Europe/Paris")["source"] == "timezone")
check("off Android there is no country and no Android time zone", region.android_place() == ("", ""))

tmp = tempfile.mkdtemp()
def fresh(tz):
    os.environ["TZ"] = tz
    path = os.path.join(tmp, tz.replace("/", "_") + ".json")
    return Settings(path), path
s, p = fresh("Europe/Paris")
st = s.region_status()
check("a first start in Europe/Paris: 868 MHz, and the Stump defaults on 868",
      s["radio"]["frequency"] == 868_000_000 and st["source"] == "timezone" and st["stump_frequency"] == 868_000_000, st)
os.environ["TZ"] = "America/Toronto"
check("it is decided once: a later time zone changes nothing", Settings(p)["radio"]["frequency"] == 868_000_000)
s.update({"radio": {"frequency": 869_525_000}})
check("once the frequency is set by hand the screen stops saying where the default came from", s.region_status()["source"] == "set")
s, p = fresh("America/Toronto")
check("a first start in America/Toronto: 915 MHz", s["radio"]["frequency"] == 915_000_000 and s["radio_region"]["region"] == "na")
old = os.path.join(tmp, "old.json")
json.dump({"radio": {"frequency": 915_000_000}, "settings_version": 4}, open(old, "w"))
os.environ["TZ"] = "Europe/Paris"
s = Settings(old)
check("an existing install keeps its frequency", s["radio"]["frequency"] == 915_000_000 and s["radio_region"]["source"] == "kept", s["radio_region"])

print("ALL PASS" if not fails else f"{fails} FAILED")
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)

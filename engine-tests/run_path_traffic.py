"""How a person or Stump is reached, for its long-press card; no nameless rows (Nov 28).

    python3 engine-tests/run_path_traffic.py

After the Local network link found its neighbours, the Network tab listed each of them as an
interface named "None" (Reticulum's AutoInterfacePeer has no name). Now they're left out of the
list (counted in their parent, as rnstatus does), and a person's or a Stump's card says how it's
reached: Wi-Fi, LoRa or internet, direct or in hops, and the bytes when it's a direct Wi-Fi
neighbour.
"""
import os, sys
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "app", "src", "main", "python"))
import RNS
from firefly.core import Core

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    fails += 0 if ok else 1

class Iface:
    def __init__(self, name=None, parent=None, rxb=0, txb=0):
        self.name, self.parent_interface, self.rxb, self.txb, self.online = name, parent, rxb, txb, True
class AutoInterface(Iface): pass
class AutoInterfacePeer(Iface): pass
class RNodeInterface(Iface): pass
class TCPClientInterface(Iface): pass

auto = AutoInterface("Local network", rxb=2900, txb=3300)
peer = AutoInterfacePeer(None, auto, rxb=1400, txb=830)
rnode = RNodeInterface("RNode 915")
tcp = TCPClientInterface("TCP host:4242")
A, B, C, D, E = ("aa" * 16, "bb" * 16, "cc" * 16, "dd" * 16, "ee" * 16)
def entry(iface, hops): return [0, b"", hops, 0, [], iface, b""]
RNS.Transport.path_table = {bytes.fromhex(A): entry(peer, 1), bytes.fromhex(B): entry(peer, 2),
                            bytes.fromhex(C): entry(rnode, 3), bytes.fromhex(D): entry(tcp, 4)}
pt = lambda h: Core.path_traffic(None, h)

r = pt(A)
check("a direct Wi-Fi neighbour: Wi-Fi, direct, with its bytes on that link",
      r == {"via": "wifi", "hops": 1, "rx": 1400, "tx": 830}, r)
r = pt(B)
check("through a Wi-Fi neighbour, 2 hops: Wi-Fi, no bytes (they aren't this person's)",
      r == {"via": "wifi", "hops": 2}, r)
check("over LoRa: LoRa and the hops, never bytes (the radio's are everyone's)", pt(C) == {"via": "lora", "hops": 3}, pt(C))
check("over a TCP link: internet", pt(D) == {"via": "tcp", "hops": 4}, pt(D))
check("no path known: none", pt(E) == {"via": None})
check("junk address: none", pt("not hex") == {"via": None} and pt(None) == {"via": None})

class Fake: pass
f = Fake(); f.iface_errors = {}
RNS.Transport.interfaces = [auto, peer, rnode]
names = [i["name"] for i in Core.interface_stats(f)]
check("the Network tab: no nameless neighbour rows, the Local network and radio stay",
      names == ["Local network", "RNode 915"], names)
print("ALL PASS" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)

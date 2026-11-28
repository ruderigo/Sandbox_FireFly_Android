"""The Local network link looks for the Wi-Fi again (Nov 28).

    python3 engine-tests/run_local_relook.py

Reproduced on a phone and an R36MAX on the same Wi-Fi: FireFly had started away from the Wi-Fi,
so its Local network link (Reticulum's AutoInterface) took up no interface. Reticulum picks its
interfaces once and never looks again, so the link sat "online" with 0 bytes, never a neighbour
of the handheld, until FireFly was quit and reopened. Now the engine attaches it afresh when the
Wi-Fi changes (an interface or link-local address that wasn't there, or another Wi-Fi network:
its sockets are bound to one), and when the Chats list is pulled down. Then it announces, at
most once a minute from here.

A: a stand-in for AutoInterface that, like Reticulum's, takes up the interfaces of its moment;
   runs anywhere. B: the real AutoInterface, when this computer has a link-local IPv6 address
   (CI runners do); started with no interface visible, then the real ones appear.
"""
import os, socket, sys, tempfile, time, shutil
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "app", "src", "main", "python"))
import RNS
from RNS.Interfaces.Interface import Interface
from firefly import core as coremod
from firefly.core import Core
from firefly.stump_session import UrllibHttp

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({str(detail)[:300]})" if detail and not ok else ""))
    fails += 0 if ok else 1

def wait(cond, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return cond()

coremod.LOCAL_NET_WATCH_S = 0.3
coremod.RELOOK_ANNOUNCE_AFTER_S = 0.3


class Bridge(UrllibHttp):
    """The Android bridge's two Wi-Fi calls: which Wi-Fi (0: none), and binding a socket to it."""
    def __init__(self):
        super().__init__()
        self.handle = 0
    def wifiNetworkHandle(self): return self.handle
    def bindSocketToWifi(self, fd): return self.handle != 0


def part_a():
    NET = {}                                     # what the phone has now: interface -> link-local

    class netinfo:
        AF_INET6 = 10

    class StandIn(Interface):
        """Takes up NET as it is when made, like AutoInterface, and keeps it."""
        made = []
        def __init__(self, owner, cfg):
            super().__init__()
            self.name, self.owner, self.netinfo = cfg["name"], owner, netinfo
            self.IN = self.OUT = True
            self.online, self.bitrate = True, 10_000_000
            self.allowed_interfaces, self.ignored_interfaces = [], []
            self.adopted_interfaces = dict(NET)
            self.spawned_interfaces, self.detached = {}, False
            self.outbound_udp_socket = None
            StandIn.made.append(self)
        def list_interfaces(self): return list(NET)
        def list_addresses(self, ifname): return {netinfo.AF_INET6: [{"addr": NET[ifname] + "%" + ifname}]}
        def descope_linklocal(self, a): return a.split("%")[0]
        def detach(self): self.online, self.detached = False, True
        def process_outgoing(self, data): pass

    class Peer(Interface):
        def __init__(self, owner, addr):
            super().__init__()
            self.owner, self.addr, self.online, self.torn = owner, addr, True, False
            self.name = f"peer {addr}"
        def detach(self): self.online = False
        def teardown(self):
            self.torn = True
            self.owner.spawned_interfaces.pop(self.addr, None)
            RNS.Transport.remove_interface(self)
        def process_outgoing(self, data): pass

    real_class = coremod._auto_interface_class
    coremod._auto_interface_class = lambda: StandIn

    tmp = tempfile.mkdtemp(prefix="ff-relook-")
    bridge = Bridge()
    c = Core(tmp, http=bridge, log=lambda *a: None)
    c.settings.update({"auto_interface": True, "log_level": 2, "radio": {"enabled": False}})
    announces = []
    real_announce = c.announce
    import threading
    def counted():                                # only re-looking's own (the engine announces for other reasons too)
        if threading.current_thread().name == "firefly-relook-announce":
            announces.append(time.time())
        real_announce()
    c.announce = counted
    c.start()
    time.sleep(0.5)

    first = c._local_network()
    check("started away from the Wi-Fi: the link took up no interface", first is not None and first.adopted_interfaces == {})
    check("...and nothing has changed yet: not stale", not c.local_network_stale())
    time.sleep(1)
    check("...so the watch leaves it alone", c._local_network() is first and len(StandIn.made) == 1)

    peer = Peer(first, "fe80::dead")             # a neighbour the old link had found
    first.spawned_interfaces[peer.addr] = peer
    RNS.Transport.interfaces.append(peer)

    NET["wlan0"] = "fe80::1"; bridge.handle = 101  # the phone joins the Wi-Fi
    check("joined a Wi-Fi: the link is stale", c.local_network_stale())
    check("the watch attaches it again, with the Wi-Fi", wait(lambda: c._local_network() is not first, 3)
          and c._local_network().adopted_interfaces == {"wlan0": "fe80::1"}, c._local_network().adopted_interfaces)
    second = c._local_network()
    check("the old link is out of Reticulum", first.detached and first not in RNS.Transport.interfaces)
    check("...and so is the neighbour it had spawned (no leftover)", peer.torn and peer not in RNS.Transport.interfaces)
    check("one Local network link, not two", sum(1 for i in c.extra_ifaces if i.name == "Local network") == 1)
    check("then it announces, so the neighbours learn our address", wait(lambda: len(announces) == 1, 3), announces)
    check("...the new link bound to the Wi-Fi it was made on", c.local_net_wifi == 101)
    time.sleep(1)
    check("settled: no more re-attaching", c._local_network() is second)

    bridge.handle = 202                           # another Wi-Fi network (same interface name)
    check("another Wi-Fi network, same interface: stale (its sockets were bound to the old one)",
          wait(lambda: c._local_network() is not second, 3))
    check("...attached again, but no second announce within the minute", (time.sleep(1) or len(announces) == 1), announces)

    third = c._local_network()
    NET["wlan0"] = "fe80::2"                      # the address changed: Reticulum follows that itself
    third.adopted_interfaces["wlan0"] = "fe80::2"
    time.sleep(1)
    check("a link-local change Reticulum already followed: left alone", c._local_network() is third)

    did = c.relook_local_network(announce=True)    # pulling Chats down
    check("pulling Chats down: attached again even when nothing changed", did and c._local_network() is not third)
    check("...the announce still at most once a minute", (time.sleep(0.8) or len(announces) == 1), announces)
    c.relook_announced_at = 0
    c.relook_local_network(announce=True)
    check("...and after the minute, it announces", wait(lambda: len(announces) == 2, 3), announces)

    NET.clear(); bridge.handle = 0                # left the Wi-Fi
    check("left the Wi-Fi: attached again with nothing", wait(lambda: getattr(c._local_network(), "adopted_interfaces", None) == {}, 3))

    c.settings.update({"auto_interface": False})
    c.reattach_optional_interfaces()
    check("Local network off in the settings: no link, never stale, the watch stays put",
          c._local_network() is None and not c.local_network_stale())
    made = len(StandIn.made)
    time.sleep(1)
    check("...nothing attached behind its back", len(StandIn.made) == made)
    c.running = False
    c.stop()
    shutil.rmtree(tmp, ignore_errors=True)
    coremod._auto_interface_class = real_class



def part_b():
    def link_local():
        try:
            return [l.split()[-1] for l in open("/proc/net/if_inet6") if l.startswith("fe80") and not l.split()[-1].startswith("lo")]
        except OSError:
            return []

    ifs = link_local()
    if not ifs:
        print("SKIP B: no link-local IPv6 address on this computer (CI runners have one)")
    else:
        from RNS.Interfaces.AutoInterface import AutoInterface
        real_list = AutoInterface.list_interfaces
        AutoInterface.list_interfaces = lambda self: []           # as if no Wi-Fi yet
        tmp = tempfile.mkdtemp(prefix="ff-relook-real-")
        bridge = Bridge()
        c = Core(tmp, http=bridge, log=lambda *a: None)
        c.settings.update({"auto_interface": True, "log_level": 2, "radio": {"enabled": False}})
        c.start()
        time.sleep(3)
        first = c._local_network()
        check("real AutoInterface, nothing visible at start: no interface taken up",
              first is not None and dict(first.adopted_interfaces) == {}, getattr(first, "adopted_interfaces", None))
        AutoInterface.list_interfaces = real_list                # the interfaces appear
        def fresh():                    # (None for a moment while the new one starts up)
            ln = c._local_network()
            return ln is not None and ln is not first and bool(dict(ln.adopted_interfaces))
        check(f"they appear ({', '.join(ifs)}): attached again, taking them up", wait(fresh, 15),
              (getattr(c._local_network(), "adopted_interfaces", None), c.iface_errors))
        second = c._local_network()
        time.sleep(3)
        check("...and then left alone (what Reticulum picks matches what we expect)", c._local_network() is second)
        c.running = False
        c.stop()
        shutil.rmtree(tmp, ignore_errors=True)



# Reticulum starts once per process: B (the real AutoInterface) runs in a process of its own.
if sys.argv[1:] == ["real"]:
    part_b()
else:
    part_a()
    import subprocess
    r = subprocess.run([sys.executable, os.path.abspath(__file__), "real"])
    check("B (in its own process)", r.returncode == 0)

print("ALL PASS" if not fails else f"{fails} FAILED")
sys.stdout.flush()
os._exit(1 if fails else 0)

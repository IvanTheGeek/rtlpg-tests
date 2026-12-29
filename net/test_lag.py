#!/usr/bin/env python3
"""test_lag.py - link aggregation: two cables that are one link.

    net/test_lag.py IMAGE [--bond] [--rtlsim build/rtlsim]

Switches a and b (tools/rtlswitch.py Net), two cables between their front ports
3 and 4, hosts h1 on a.1, h3 on a.2 and h2 on b.1, configured only through the
firmware's CLI (lib/fwcli.py). With a static LAG on both switches, checks:
- a broadcast of h1's reaches h2 once: the two cables aren't a loop;
- h1 reaches h2, and a's l2 table has it behind the LAG;
- the broadcasts of 40 senders are spread over both cables, and b knows the
  senders behind the LAG until they have been silent for its ageing time;
- 40 addresses behind h2 that say no more: either cable pulled, a knows them all,
  the chip's count on that port stays until they send something through the other,
  and h3 hears nothing of what h1 sends them; both pulled, a knows none;
- either cable pulled, h1 still reaches h2, and b's own address.
Then with LACP on both: both ports get into the LAG; a broadcast, and either
cable pulled, as before. But then the firmware takes the port out of the LAG,
and whether the chip forgets the port's addresses isn't known. So h1 asks for
the address anew, which a host does by itself after some seconds. With the
static LAG it mustn't need to, so there it can't: h1 has the addresses for good.

--bond: one switch, its front ports 3 and 4 with LACP, and a Linux host with
the two in a bond (802.3ad): both ends have both ports in; a broadcast of h1's
reaches the bond once; either cable pulled, h1 still reaches it.

RTLPlayground's doc/link_aggregation.md and doc/lacp.md have these tests with
real switches. Needs sudo, --bond the kernel's bonding module; skipped without.
"""
import argparse, os, re, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
from privovs import sudo
import fwcli
from console import PROMPT

failures = 0
IP = {"a": "192.168.2.2", "b": "192.168.2.3", "h1": "192.168.2.11", "h2": "192.168.2.12", "p3": "192.168.2.13"}
# In a host's namespace: COUNT broadcasts, each from a MAC of its own, or with "to" a frame to each of these; and how many
# come to DEV in a second. The EtherType is one for local use; 0x88b5, the other, is the firmware's own announcements'
SEND = """
import socket, sys
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind(("eth0", 0))
for i in range(int(sys.argv[1])):
    one = bytes((2, 0xee, 0, 0, 0, i))
    s.send((one + s.getsockname()[4] if "to" in sys.argv else b"\\xff" * 6 + one) + b"\\x88\\xb6" + bytes(46))
"""
HEAR = """
import socket, sys, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x88b6))
s.bind((sys.argv[1], 0x88b6))
s.settimeout(0.1)
print("ready", flush=True)
n, end = 0, time.time() + 1
while time.time() < end:
    try:
        s.recv(100)
        n += 1
    except TimeoutError:
        pass
print(n)
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond
    return cond


def until(cond, timeout):
    end = time.time() + timeout
    while not cond():
        if time.time() > end:
            return False
        time.sleep(0.2)
    return True


class Bench:
    """The topology, running, each switch with an address and these settings"""

    def __init__(self, a, topo, *settings):
        self.fw = {}
        self.net = Net(a.image, topo, a.rtlsim, prefix=f"g{os.getpid() % 10000}", stderr=open(os.devnull, "w"))

        def setup(net):		# before the controllers attach: until then two cables carry nothing
            for name, lab in net.labs.items():
                self.fw[name] = fwcli.FwCli(fwcli.console_sender(lab.console))
                self.fw[name].config(f"ip {IP[name]}", *settings)
        try:
            self.net.start(ready=PROMPT, after_boot=setup)
        except BaseException:
            self.net.stop()
            raise
        time.sleep(1)

    def reaches(self, host, anew=False):
        """Within 10 s, which a busy machine may take to see a cable pulled and to learn where an address is now"""
        if anew:
            self.net.sh("h1", "ip", "neigh", "flush", "dev", "eth0", "nud", "all")
        return until(lambda: self.net.sh("h1", "ping", "-c", "3", "-i", "0.1", "-W", "1", IP[host]).returncode == 0, 10)

    def heard(self, sender, how, hosts, dev="eth0"):
        """The sender sends (SEND's arguments): how many get to each of the hosts"""
        ears = [subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", self.net.host_ns(h), sys.executable, "-c", HEAR, dev],
                                 stdout=subprocess.PIPE, text=True) for h in hosts]
        for p in ears:
            p.stdout.readline()
        self.net.sh(sender, sys.executable, "-c", SEND, *how, check=True)
        return [int(p.communicate()[0]) for p in ears]

    def broadcasts(self, n, host, dev="eth0"):
        """h1 sends n: how many get to the host"""
        return self.heard("h1", [str(n)], [host], dev)[0]

    def ports(self, *want):
        """Within 20 s, LACP has these ports in LAG 1 on every switch"""
        return until(lambda: all(fw.read("lacp show").get("state.lag.1.active") == ",".join(want) for fw in self.fw.values()), 20)


def between_switches(a):
    b = Bench(a, {"switches": {"a": {}, "b": {"args": ["--ageing", "8"]}}, "links": [["a.3", "b.3"], ["a.4", "b.4"]],
                  "hosts": {"h1": {"port": "a.1", "ip": IP["h1"] + "/24"}, "h2": {"port": "b.1", "ip": IP["h2"] + "/24"}, "h3": {"port": "a.2"}}},
              "lag 1 3 4")
    net = b.net

    def sent():
        """Frames out of a's ports 3 and 4 so far"""
        return [int(sudo("ip", "netns", "exec", net.labs["a"].ns, "cat", f"/sys/class/net/{net.cables[e]}/statistics/tx_packets").stdout)
                for e in ("a.3", "a.4")]

    def pulled(kind, ok, anew=False):
        for f, other in ("34", "43"):
            net.link(f"a.{f}", False)
            check(ok(other) and b.reaches("h2", anew) and b.reaches("b", anew),
                  f"{kind}: the cable between the ports {f} pulled, h1 still reaches h2 and b")
            net.link(f"a.{f}", True)
            ok("3", "4")
    try:
        got = b.broadcasts(1, "h2")
        if not check(got == 1, f"a static LAG on both switches: a broadcast of h1's reaches h2 once ({got})"):
            print("lag: the two cables are a loop, the rest is left out")
            return
        check(b.reaches("h2"), "h1 reaches h2")
        mac = re.search(r"link/ether ([0-9a-f:]+)", net.sh("h2", "ip", "link", "show", "eth0").stdout).group(1)
        got = b.fw["a"].read("l2").get(f"state.l2.{mac}/1", "")
        check("lag 1" in got, f"a's l2 table has h2 behind the LAG ({got})")
        before, got = sent(), b.broadcasts(40, "h2")	# with the other addresses, no more than one page of the l2 table
        each = [y - x for x, y in zip(before, sent())]
        check(got == 40 and min(each) > 5, f"40 senders' broadcasts reach h2 once each ({got}), over both cables ({each[0]} and {each[1]})")

        def known(name="b"):
            return sum(k.startswith("state.l2.02:ee:") and "lag 1" in v for k, v in b.fw[name].read("l2").items())
        got = known()
        check(got == 40 and until(lambda: not known(), 25), f"b knows {got} of them behind the LAG, and none once they have aged out")

        def port(f, what):
            return b.fw["a"].read("stat").get(f"state.port.{f}.{what}")
        b.heard("h2", ["40"], ["h1"])		# the same addresses, behind h2 now
        got = known("a")
        for f in "34":
            count = [int(port(f, "macs"))]
            net.link(f"a.{f}", False)
            until(lambda: port(f, "link") == "down", 10)
            count.append(int(port(f, "macs")))
            got = got, known("a"), *b.heard("h1", ["40", "to"], ["h2", "h3"])
            check(got == (40, 40, 40, 0), f"40 silent addresses behind the LAG, the cable between the ports {f} pulled: a knew and "
                  f"knows {got[:2]}, and of h1's frame to each h2 gets {got[2]}, h3 {got[3]}")
            b.heard("h2", ["40"], ["h1"])
            count.append(int(port(f, "macs")))		# h2 and b, which it may know there too, speak when they like
            check(5 < count[0] - 2 <= count[1] <= count[0] + 2 and count[2] <= 2,
                  f"the chip's count of addresses on port {f}: before, then, and once the 40 have sent something {count}")
            net.link(f"a.{f}", True)
            until(lambda: port(f, "link") == "up", 10)
            got = known("a")
        for up in (False, True):
            for e in ("a.3", "a.4"):
                net.link(e, up)
            if not up:
                check(got == 40 and until(lambda: not known("a"), 10), f"both cables pulled: a knew {got}, and now none of them")
        b.reaches("b")
        for host in ("h2", "b"):
            net.sh("h1", "ip", "neigh", "change", IP[host], "dev", "eth0", "nud", "permanent", check=True)
        pulled("static", lambda *ports: True)

        for up in (False, True):		# with the cables out: until LACP has both ports, they are two links
            for e in ("a.3", "a.4"):
                net.link(e, up)
            if not up:
                for fw in b.fw.values():
                    fw.config("lag 1 lacp 3 4")
        check(b.ports("3", "4"), "LACP on both: ports 3 and 4 in the LAG on both")
        got = b.broadcasts(1, "h2")
        check(got == 1, f"a broadcast of h1's reaches h2 once ({got})")
        pulled("LACP", b.ports, anew=True)
    finally:
        net.stop()


def with_bond(a):
    b = Bench(a, {"switches": {"a": {}}, "hosts": {"h1": {"port": "a.1", "ip": IP["h1"] + "/24"}, "p3": {"port": "a.3"}, "p4": {"port": "a.4"}}},
              "lag 1 lacp 3 4")
    net = b.net

    def bond(*cmd):
        return net.sh("p3", *cmd, check=True).stdout

    def linux(ports):
        """The bond's active aggregator has so many ports"""
        return until(lambda: f"Number of ports: {ports}\n" in bond("cat", "/proc/net/bonding/bond0"), 20)
    try:
        net.sh("p4", "ip", "link", "set", "eth0", "down", check=True)		# port 4's end, into port 3's host
        net.sh("p4", "ip", "link", "set", "eth0", "name", "eth1", "netns", net.host_ns("p3"), check=True)
        bond("ip", "link", "add", "bond0", "type", "bond", "mode", "802.3ad", "miimon", "100", "lacp_rate", "fast")
        for dev in ("eth0", "eth1"):
            bond("ip", "link", "set", dev, "down")
            bond("ip", "link", "set", dev, "master", "bond0")
        bond("ip", "link", "set", "bond0", "up")
        bond("ip", "addr", "add", IP["p3"] + "/24", "dev", "bond0")
        check(b.ports("3", "4") and linux(2), "LACP with a Linux bond: both ports in, at both ends")
        got = b.broadcasts(1, "p3", "bond0")
        check(got == 1, f"a broadcast of h1's reaches the bond once ({got})")
        for dev, other in (("eth0", "4"), ("eth1", "3")):
            bond("ip", "link", "set", dev, "down")
            check(b.ports(other) and linux(1) and b.reaches("p3", anew=True), f"the bond's {dev} down: h1 reaches it over port {other}")
            bond("ip", "link", "set", dev, "up")
            b.ports("3", "4")
        check(linux(2), "both up again: both ports in")
    finally:
        net.stop()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--bond", action="store_true")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("lag: no passwordless sudo, skipped")
        return 0
    if a.bond and not os.path.exists("/sys/module/bonding") and sudo("modprobe", "bonding", check=False).returncode:
        print("lag: no bonding module, skipped")
        return 0
    (with_bond if a.bond else between_switches)(a)
    print("test_lag: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

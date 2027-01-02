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
- either port switched off on a, its cable left in: all that 40 senders send to
  all still arrives, both ways;
- either cable pulled, h1 still reaches h2, and b's own address.
Then with LACP on both: both ports get into the LAG; a broadcast, and either
cable pulled, as before. The firmware takes the port out of the LAG then, and
the chip forgets the port's addresses, so what h1 sends to 40 silent ones all
gets to h2, and h3 hears what goes to those that a no longer knows.
h1 has the others' addresses for good: a host that asks for one anew would be
found again by that alone.

--bond: one switch, its front ports 3 and 4 with LACP, and a Linux host with
the two in a bond (802.3ad): both ends have both ports in; a broadcast of h1's
reaches the bond once; either cable pulled, h1 still reaches it.

RTLPlayground's doc/link_aggregation.md and doc/lacp.md have these tests with
real switches. Needs sudo, --bond the kernel's bonding module; skipped without.
"""
import argparse, os, re, subprocess, sys, tempfile, threading
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
from privovs import sudo
import fwcli
from console import PROMPT, boot_mac
from waits import becomes, settled, until

failures = 0
IP = {"a": "192.168.2.2", "b": "192.168.2.3", "h1": "192.168.2.11", "h2": "192.168.2.12", "p3": "192.168.2.13"}
# In a host's namespace: COUNT broadcasts, each from a MAC of its own, or with "to" a frame to each of these, or with "end"
# instead one from the host's own MAC that says so; and how many come to DEV until stdin ends, with a line for each "end".
# The EtherType is one for local use; 0x88b5, the other, is the firmware's own announcements'
SEND = """
import socket, sys
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind(("eth0", 0))
if sys.argv[1] == "end":
    sys.exit(s.send(b"\\xff" * 6 + s.getsockname()[4] + b"\\x88\\xb6end" + bytes(43)) != 60)
for i in range(int(sys.argv[1])):
    one = bytes((2, 0xee, 0, 0, 0, i))
    s.send((one + s.getsockname()[4] if "to" in sys.argv else b"\\xff" * 6 + one) + b"\\x88\\xb6" + bytes(46))
"""
HEAR = """
import select, socket, sys
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x88b6))
s.bind((sys.argv[1], 0x88b6))
print("ready", flush=True)
n = 0
while sys.stdin not in select.select([s, sys.stdin], [], [])[0]:
    if s.recv(100)[14:17] == b"end":
        print("end", flush=True)
    else:
        n += 1
print(n)
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond
    return cond


class Ear:
    """How many of SEND's frames come to a host"""

    def __init__(self, ns, dev):
        self.p = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", ns, sys.executable, "-c", HEAR, dev],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.p.stdout.readline()
        self.said = []
        self.hearing = threading.Thread(target=self.hear)
        self.hearing.start()

    def hear(self):
        for line in self.p.stdout:
            self.said.append(line.strip())

    def heard(self):
        self.p.stdin.close()
        self.hearing.join()
        self.p.wait()
        return int(self.said[-1])


class Bench:
    """The topology, running, each switch with an address and these settings"""

    def __init__(self, a, topo, *settings):
        self.fw, self.trace = {}, tempfile.NamedTemporaryFile("w")		# rtlsim's
        self.net = Net(a.image, topo, a.rtlsim, prefix=f"g{os.getpid() % 10000}", stderr=self.trace)

        def setup(net):		# before the controllers attach: until then two cables carry nothing
            for name, lab in net.labs.items():
                self.fw[name] = fwcli.FwCli(fwcli.console_sender(lab.console))
                self.fw[name].config(f"ip {IP[name]}", *settings)
        try:
            self.net.start(ready=PROMPT, after_boot=setup)
        except BaseException:
            self.net.stop()
            raise
        self.in_force()

    def in_force(self):
        """Open vSwitch has all settings, on both switches"""
        for sw, h in zip(self.fw, ("h1", "h2")):
            settled(self.net.labs[sw], self.net.host_ns(h), IP[sw])

    def reaches(self, host):
        """In the end: it takes a moment to see a cable pulled, and to learn where an address is now"""
        return until(lambda: self.net.sh("h1", "ping", "-c", "3", "-i", "0.1", "-W", "1", IP[host]).returncode == 0)

    def has(self, host, mac):
        """h1 has the host's address for good: it won't ask for it anew"""
        self.net.sh("h1", "ip", "neigh", "replace", IP[host], "lladdr", mac, "dev", "eth0", "nud", "permanent", check=True)

    def heard(self, sender, how, hosts, dev="eth0"):
        """The sender sends (SEND's arguments): how many get to each of the hosts. All have, once a last one has, and another
        that was sent after that"""
        self.in_force()
        ears = [Ear(self.net.host_ns(h), dev) for h in hosts]
        self.net.sh(sender, sys.executable, "-c", SEND, *how, check=True)
        for n in 1, 2:
            self.net.sh(sender, sys.executable, "-c", SEND, "end", check=True)
            until(lambda: all(e.said.count("end") >= n for e in ears))
        return [e.heard() for e in ears]

    def broadcasts(self, n, host, dev="eth0"):
        """h1 sends n: how many get to the host"""
        return self.heard("h1", [str(n)], [host], dev)[0]

    def ports(self, *want):
        """LACP gets these ports into LAG 1 on every switch. That may take it a while: an end that hears nothing for 4 s sends
        its next frame only after 30, and as long as both cables are links of their own, they are a loop"""
        return until(lambda: all(fw.read("lacp show").get("state.lag.1.active") == ",".join(want) for fw in self.fw.values()), 180)


def between_switches(a):
    b = Bench(a, {"switches": {"a": {}, "b": {"args": ["--ageing", "8", "--trace-of"]}}, "links": [["a.3", "b.3"], ["a.4", "b.4"]],
                  "hosts": {"h1": {"port": "a.1", "ip": IP["h1"] + "/24"}, "h2": {"port": "b.1", "ip": IP["h2"] + "/24"}, "h3": {"port": "a.2"}}},
              "lag 1 3 4")
    net = b.net

    def sent():
        """Frames out of a's ports 3 and 4 so far"""
        return [int(sudo("ip", "netns", "exec", net.labs["a"].ns, "cat", f"/sys/class/net/{net.cables[e]}/statistics/tx_packets").stdout)
                for e in ("a.3", "a.4")]

    def pulled(kind, ok):
        for f, other in ("34", "43"):
            if kind == "LACP":
                b.heard("h2", ["40"], ["h1"])
                before = becomes(lambda: known("a"), 40)
            net.link(f"a.{f}", False)
            check(ok(other) and b.reaches("h2") and b.reaches("b"), f"{kind}: the cable between the ports {f} pulled, h1 still reaches h2 and b")
            if kind == "LACP":
                # after 3 s without a word from b, as on a busy machine, LACP lets go of the other port, too, for a moment:
                # the chip keeps its addresses, and the l2 table has them behind the port meanwhile, not behind the LAG
                left, got = known("a", f"lag 1|port {other}"), b.heard("h1", ["40", "to"], ["h2", "h3"])
                check(before == 40 and 0 < left < 40 and got == [40, 40 - left], f"... and the 40 silent addresses: a knew {before} and knows "
                      f"{left}, and of h1's frame to each h2 gets {got[0]}, h3 {got[1]}")
            net.link(f"a.{f}", True)
            ok("3", "4")
    try:
        got = b.broadcasts(1, "h2")
        if not check(got == 1, f"a static LAG on both switches: a broadcast of h1's reaches h2 once ({got})"):
            print("lag: the two cables are a loop, the rest is left out")
            return
        check(b.reaches("h2"), "h1 reaches h2")
        mac = re.search(r"link/ether ([0-9a-f:]+)", net.sh("h2", "ip", "link", "show", "eth0").stdout).group(1)
        until(lambda: "lag 1" in b.fw["a"].read("l2").get(f"state.l2.{mac}/1", ""))
        got = b.fw["a"].read("l2").get(f"state.l2.{mac}/1", "")
        check("lag 1" in got, f"a's l2 table has h2 behind the LAG ({got})")
        before, got = sent(), b.broadcasts(40, "h2")	# with the other addresses, no more than one page of the l2 table
        each = [y - x for x, y in zip(before, sent())]
        check(got == 40 and min(each) > 5, f"40 senders' broadcasts reach h2 once each ({got}), over both cables ({each[0]} and {each[1]})")

        def known(name="b", where="lag 1"):
            return sum(k.startswith("state.l2.02:ee:") and bool(re.search(rf"\b({where})\b", v)) for k, v in b.fw[name].read("l2").items())

        def aged_out():
            """How many of them b had and has no longer, by its trace"""
            with open(b.trace.name) as f:
                last = {mac: what for what, mac in re.findall(r"FAB: (learned|aged out) (02:ee:\S+)", f.read())}
            return sum(what == "aged out" for what in last.values())
        for _ in range(20):		# once more if some have aged out before b was asked, as they may on a busy machine
            if (got := known()) == 40 or not aged_out():
                break
            b.broadcasts(40, "h2")
        # the l2 table isn't read before all have: the older firmware's list never ends if the first one goes meanwhile
        check(got == 40 and until(lambda: aged_out() == 40) and not known(), f"b knows {got} of them behind the LAG, and none once they have aged out")

        def port(f, what, sw="a"):
            return b.fw[sw].read("stat").get(f"state.port.{f}.{what}")

        def cable(f, up):
            """The one between the ports f, pulled or plugged in, until both switches have seen it"""
            net.link(f"a.{f}", up)
            until(lambda: all(port(f, "link", sw) == ("up" if up else "down") for sw in "ab"))
        b.heard("h2", ["40"], ["h1"])		# the same addresses, behind h2 now
        for f in "34":
            got = becomes(lambda: known("a"), 40)
            count = [int(port(f, "macs"))]
            cable(f, False)
            count.append(int(port(f, "macs")))
            got = got, known("a"), *b.heard("h1", ["40", "to"], ["h2", "h3"])
            check(got == (40, 40, 40, 0), f"40 silent addresses behind the LAG, the cable between the ports {f} pulled: a knew and "
                  f"knows {got[:2]}, and of h1's frame to each h2 gets {got[2]}, h3 {got[3]}")
            b.heard("h2", ["40"], ["h1"])
            until(lambda: int(port(f, "macs")) <= 2)
            count.append(int(port(f, "macs")))		# h2 and b, which it may know there too, speak when they like
            check(5 < count[0] - 2 <= count[1] <= count[0] + 2 and count[2] <= 2,
                  f"the chip's count of addresses on port {f}: before, then, and once the 40 have sent something {count}")
            cable(f, True)
        got = becomes(lambda: known("a"), 40)
        for up in (False, True):
            for f in "34":
                cable(f, up)
            if not up:
                check(got == 40 and not known("a"), f"both cables pulled: a knew {got}, and now none of them")
        for f in "34":
            b.fw["a"].config(f"port {f} off")
            ok = until(lambda: port(f, "link", "a") == port(f, "link", "b") == "down")
            got = *b.heard("h1", ["40"], ["h2"]), *b.heard("h2", ["40"], ["h1"])
            check(ok and got == (40, 40), f"a's port {f} off: 40 senders' broadcasts reach h2, and h1 those the other way {got}")
            b.fw["a"].config(f"port {f} on")
            until(lambda: port(f, "link", "a") == port(f, "link", "b") == "up")
        b.has("h2", mac)
        b.has("b", boot_mac(net.labs["b"].console))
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
        pulled("LACP", b.ports)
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
        return until(lambda: f"Number of ports: {ports}\n" in bond("cat", "/proc/net/bonding/bond0"), 180)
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
        b.has("p3", bond("cat", "/sys/class/net/bond0/address").strip())
        for dev, other in (("eth0", "4"), ("eth1", "3")):
            bond("ip", "link", "set", dev, "down")
            check(b.ports(other) and linux(1) and b.reaches("p3"), f"the bond's {dev} down: h1 reaches it over port {other}")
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

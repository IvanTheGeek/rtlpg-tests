#!/usr/bin/env python3
"""test_spare_cable.py - two switches with two cables between them, and spanning tree on.

    net/test_spare_cable.py IMAGE [--rtlsim build/rtlsim]

One of the cables is a spare: the firmware of the switch that isn't the root
blocks its end. Switches a and b (tools/rtlswitch.py Net), cables between their
front ports 3 and between their front ports 4, host h1 on a.1 and h2 on b.1.
Checks:
- of the four ends one is blocked, and the hosts reach each other and both
  switches;
- what that switch sends by itself leaves by the working cable alone: its
  broadcasts, for a syslog server that isn't there, reach each host once, and
  the other switch knows its address at that cable. By the spare one, too, they
  would reach the hosts twice, and the address could be known there, where the
  switch takes nothing in;
- LLDP and LACP, which the firmware sends to each port by name, leave by both.
  Once the other switch has learned who sent that, it still knows this one at
  the working cable, and a computer behind it gets an answer;
- what goes to a port by name, BPDUs too, comes from an address of that port,
  and never from the switch's own. Here the switches' addresses end in 7, which
  is the chip's number for front port 4;
- with the working cable pulled, the spare one takes over, for the switch's
  broadcasts as well.
Needs sudo; skipped without it.
"""
import argparse, os, re, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
import fwcli
from console import PROMPT
from waits import settled, until

failures = 0
IP = {"a": "192.168.2.2", "b": "192.168.2.3", "h1": "192.168.2.11", "h2": "192.168.2.12"}
NOBODY = "192.168.2.250"
PHYS = {"1": 4, "3": 6, "4": 7}		# front ports on the SWTG024AS
BLOCKING, FORWARDING = 1, 3		# in MSTP_STATES, 2 bits a port
CABLES = [["a.3", "b.3"], ["a.4", "b.4"]]
# in a namespace: for a line in, a line out for each frame that has arrived at the interface since the last one, its addresses
# and EtherType, and an empty one
HEAR = """
import socket, sys
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.setsockopt(socket.SOL_SOCKET, 33, 1 << 24)	# SO_RCVBUFFORCE
s.bind((sys.argv[1], 3))
print("ready", flush=True)
for line in sys.stdin:
    for _ in range(100000):		# a loop's frames would never end
        try:
            f, a = s.recvfrom(2048, socket.MSG_DONTWAIT)
        except BlockingIOError:
            break
        except OSError:			# once, when the cable is pulled at this end
            continue
        if a[2] != socket.PACKET_OUTGOING:
            print(f[:14].hex())
    print(flush=True)
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


class Ear:
    def __init__(self, ns, dev):
        self.p = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", ns, sys.executable, "-c", HEAR, dev],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.p.stdout.readline()
        self.frames = []

    def count(self, frame):
        """How many such frames have come so far, which end like this"""
        print(file=self.p.stdin, flush=True)
        while (line := self.p.stdout.readline()) > "\n":
            self.frames.append(line.strip())
        return sum(f.endswith(frame) for f in self.frames)

    def stop(self):
        self.p.stdin.close()
        self.p.wait()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("spare_cable: no passwordless sudo, skipped")
        return 0
    topo = {"switches": {"a": {}, "b": {}}, "links": CABLES,
            "hosts": {"h1": {"port": "a.1", "ip": IP["h1"] + "/24"}, "h2": {"port": "b.1", "ip": IP["h2"] + "/24"}}}
    net = Net(a.image, topo, a.rtlsim, prefix=f"s{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
    fw, ears = {}, {}

    def settings(net):		# before the cables carry anything: never a loop
        for sw in "ab":
            fw[sw] = fwcli.FwCli(fwcli.console_sender(net.labs[sw].console))
            fw[sw].config(f"ip {IP[sw]}", "stp on")

    def states():
        """{end: its two bits in MSTP_STATES}, of the cables' ends and the hosts' ports"""
        v = {sw: int(re.search(r"VAL: 0x([0-9a-f]+)", fw[sw].cmd("regget 5310"))[1], 16) for sw in "ab"}
        return {f"{sw}.{f}": v[sw] >> 2 * PHYS[f] & 3 for sw in "ab" for f in PHYS}

    def ping(host, to):
        return net.sh(host, "ping", "-c", "2", "-i", "0.2", "-W", "1", IP[to]).returncode == 0

    try:
        net.start(ready=PROMPT, after_boot=settings)
        until(lambda: sorted(states().values()) == [BLOCKING] + [FORWARDING] * 5, 180)
        s = states()
        blocked = [e for e, v in s.items() if v != FORWARDING]
        check(len(blocked) == 1 and blocked[0][2] in "34", f"spanning tree blocks one end of one cable: {blocked}, {s}")
        if failures:
            return 1
        spare, sw = blocked[0], blocked[0][0]			# sw: the switch that isn't the root
        other = {"a": "b", "b": "a"}[sw]
        cable = f"{sw}.{'3' if spare[2] == '4' else '4'}"	# its working one
        far = {"a": "h1", "b": "h2"}[other]			# the host behind the other switch
        there = {e: x for l in CABLES for e, x in (l, l[::-1])}	# a cable's other end
        check(all(until(lambda: ping(h, to)) for h, to in (("h1", "h2"), ("h1", "a"), ("h1", "b"), ("h2", "a"), ("h2", "b"))),
              "the hosts reach each other and both switches")
        mac = re.search(r"lladdr ([0-9a-f:]+)", net.sh(far, "ip", "neigh", "show", IP[sw]).stdout)[1]
        own = mac.replace(":", "")
        ears.update({h: Ear(net.host_ns(h), "eth0") for h in ("h1", "h2")})
        ears.update({e: Ear(net.labs[e[0]].ns, net.cables[e]) for e in there})

        def through():
            """All that the switch has sent has come to both hosts: so has its answer to a ping, which it sent after that"""
            for h in "h1", "h2":
                settled(net.labs[sw], net.host_ns(h), IP[sw])

        def heard(frame, on, off):
            """How often each ear hears such a frame of the switch's from one command to the other, which comes after the first"""
            before = {k: e.count(frame) for k, e in ears.items()}
            new = lambda: {k: e.count(frame) - before[k] for k, e in ears.items()}
            fw[sw].config(*on)
            fw[sw].send("regget 5310")		# a line for the log
            until(lambda: any(new().values()))
            fw[sw].config(off)
            through()
            return new()

        def broadcasts():
            """The switch logs to a server that isn't there, and asks for its address"""
            return heard("ff" * 6 + own + "0806", [f"syslog ip {NOBODY}", "syslog on"], "syslog off")

        n = broadcasts()
        once = n[there[cable]]
        check(once > 0 and n[there[spare]] == 0, f"a broadcast of switch {sw}'s own leaves by the working cable alone: {n}")
        check(once > 0 and n["h1"] == n["h2"] == once, f"each host hears it once: {n['h1']} and {n['h2']} of {once}")
        row = fw[other].read("l2").get(f"state.l2.{mac}/1", "")
        check(f"port {there[cable][2]} " in row and until(lambda: ping(far, sw)),
              f"switch {other} knows {sw}'s address at that cable, and {far} still reaches it: {row!r}")

        def known(mac):
            """The port at which the other switch knows this address"""
            return fw[other].read("l2").get(f"state.l2.{mac}/1", "").partition("port ")[2][:1]
        fw[other].config("lldp on")		# or it passes on what comes, by the other cable too
        for what, frame, on, off in ("LLDP", "88cc", "lldp on", "lldp off"), ("LACP", "8809", "lag 1 lacp 3 4", "lag 1 d"):
            before = {e: ears[e].count(frame) for e in (there[cable], there[spare])}
            fw[sw].config(on)
            check(until(lambda: all(ears[e].count(frame) > n for e, n in before.items())), f"{what}, sent to each port by name, leaves by both cables")
            sender = next((":".join(re.findall("..", f[12:24])) for f in reversed(ears[there[spare]].frames) if f.endswith(frame)), "")
            until(lambda: known(sender) == there[spare][2])
            at, answer = known(mac), net.sh(far, "ping", "-c", "1", "-W", "1", IP[sw]).returncode == 0
            fw[sw].config(off)
            check(at == there[cable][2] and answer, f"and switch {other} still knows {sw} at port {there[cable][2]}: at {at or 'none'}, "
                  f"and {far} gets {'an' if answer else 'NO'} answer")
        bpdu_etc = lambda e: {f[12:24] for f in ears[e].frames if f.startswith("0180c2")}
        until(lambda: all(ears[e].count("") and bpdu_etc(e) for e in there))
        by = {there[e]: sorted(bpdu_etc(e)) for e in there}
        macs = {s: re.search(r"lladdr ([0-9a-f:]+)", net.sh(far, "ip", "neigh", "show", IP[s]).stdout)[1].replace(":", "") for s in "ab"}
        check(all(len(s) == 1 for s in by.values()) and len({s[0] for s in by.values()} | set(macs.values())) == 6,
              f"each port's own frames come from an address of its own: {by}, and the switches' are {macs}")

        net.link(cable, False)
        start = time.time()
        check(until(lambda: ping(far, sw), 180), f"that cable pulled: {far} reaches switch {sw} by the spare one, after {time.time() - start:.1f} s")
        n = broadcasts()
        once = n[there[spare]]
        check(once > 0 and n["h1"] == n["h2"] == once, f"its broadcasts leave by that one now, and each host hears them once: {n}")
    finally:
        for e in ears.values():		# before their interfaces go
            e.stop()
        net.stop()
    print("test_spare_cable: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

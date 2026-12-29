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
- LLDP, which the firmware sends to each port by name, leaves by both;
- with the working cable pulled, the spare one takes over, for the switch's
  broadcasts as well.
Needs sudo; skipped without it.
"""
import argparse, os, re, subprocess, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
import fwcli
from console import PROMPT

failures = 0
IP = {"a": "192.168.2.2", "b": "192.168.2.3", "h1": "192.168.2.11", "h2": "192.168.2.12"}
NOBODY = "192.168.2.250"
PHYS = {"1": 4, "3": 6, "4": 7}		# front ports on the SWTG024AS
FORWARDING = 3				# in MSTP_STATES, 2 bits a port
CABLES = [["a.3", "b.3"], ["a.4", "b.4"]]
# in a namespace: a line out for each frame that arrives at the interface, its addresses and EtherType
HEAR = """
import socket, sys, threading
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind((sys.argv[1], 3))
def hear():
    while True:
        f, a = s.recvfrom(2048)
        if a[2] != socket.PACKET_OUTGOING:
            print(f[:14].hex(), flush=True)
threading.Thread(target=hear, daemon=True).start()
print("ready", flush=True)
sys.stdin.read()
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def until(cond, timeout):
    end = time.time() + timeout
    while not (ok := cond()) and time.time() < end:
        time.sleep(0.1)
    return ok


class Ear:
    def __init__(self, ns, dev):
        self.p = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", ns, sys.executable, "-c", HEAR, dev],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.p.stdout.readline()
        self.heard = []
        threading.Thread(target=self.hear, daemon=True).start()

    def hear(self):
        for line in self.p.stdout:
            self.heard.append(line.strip())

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
        until(lambda: sorted(states().values())[1:] == [FORWARDING] * 5, 30)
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
        check(ping("h1", "h2") and ping("h1", "a") and ping("h1", "b") and ping("h2", "a") and ping("h2", "b"),
              "the hosts reach each other and both switches")
        mac = re.search(r"lladdr ([0-9a-f:]+)", net.sh(far, "ip", "neigh", "show", IP[sw]).stdout)[1]
        own = mac.replace(":", "")
        ears.update({h: Ear(net.host_ns(h), "eth0") for h in ("h1", "h2")})
        ears.update({e: Ear(net.labs[other].ns, net.cables[e]) for e in (there[cable], there[spare])})

        def heard(frame, on, off):
            """How often each ear hears such a frame of the switch's from one command to the other, which comes after the first"""
            before = {k: e.heard.count(frame) for k, e in ears.items()}
            new = lambda: {k: e.heard.count(frame) - n for (k, e), n in zip(ears.items(), before.values())}
            fw[sw].config(*on)
            fw[sw].send("regget 5310")		# a line for the log
            until(lambda: any(new().values()), 5)
            fw[sw].config(off)
            time.sleep(0.5)			# all of them have arrived
            return new()

        def broadcasts():
            """The switch logs to a server that isn't there, and asks for its address"""
            return heard("ff" * 6 + own + "0806", [f"syslog ip {NOBODY}", "syslog on"], "syslog off")

        n = broadcasts()
        once = n[there[cable]]
        check(once > 0 and n[there[spare]] == 0, f"a broadcast of switch {sw}'s own leaves by the working cable alone: {n}")
        check(once > 0 and n["h1"] == n["h2"] == once, f"each host hears it once: {n['h1']} and {n['h2']} of {once}")
        row = fw[other].read("l2").get(f"state.l2.{mac}/1", "")
        check(f"port {there[cable][2]} " in row and ping(far, sw),
              f"switch {other} knows {sw}'s address at that cable, and {far} still reaches it: {row!r}")
        n = heard("0180c200000e" + own + "88cc", ["lldp on"], "lldp off")
        check(n[there[cable]] > 0 and n[there[spare]] > 0, f"LLDP, sent to each port by name, leaves by both cables: {n}")

        net.link(cable, False)
        start = time.time()
        check(until(lambda: ping(far, sw), 40), f"that cable pulled: {far} reaches switch {sw} by the spare one, after {time.time() - start:.1f} s")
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

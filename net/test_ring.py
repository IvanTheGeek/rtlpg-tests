#!/usr/bin/env python3
"""test_ring.py - three switches in a ring, and spanning tree on.

    net/test_ring.py IMAGE [--rtlsim build/rtlsim]

Switches a, b and c (tools/rtlswitch.py Net), a cable between each two of them, and a host on each one's front port 4. a is
the root and b the next best one, so spanning tree shuts the cable between b and c, at c's end. Each cable is pulled and put
back, one after the other, and then both of a's at once, so that b takes over as the root. Each time spanning tree comes to
rest, and once no BPDU speaks of a change any more:
- that one end is shut if all three cables are in, and nothing is if one is out;
- a host's broadcast gets to each other one once, and a frame for one of them arrives though that one has said nothing since
  the change: no switch looks for it where it was before. These frames come from addresses that aren't the hosts' own;
- each host reaches the other hosts and all three switches.
The spare cable's own way out and back costs nobody a broadcast. No broadcast ever comes back to its sender: that takes a
loop. And an end that is to open doesn't wait: it opens once the other one has agreed, though it was the way to the root a
few seconds before, and never by way of "learning", where it would spend 15 s.
Needs sudo; skipped without it.
"""
import argparse, collections, os, re, subprocess, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
import fwcli
from console import PROMPT, boot_mac
from waits import until

failures = 0
IP = {"a": "192.168.2.2", "b": "192.168.2.3", "c": "192.168.2.4",
      "h1": "192.168.2.11", "h2": "192.168.2.12", "h3": "192.168.2.13"}
HOSTS = {"h1": "a", "h2": "b", "h3": "c"}
PRIO = {"a": 2, "b": 4, "c": 8}
# The end to pull, and the one to listen at. None is front port 4: these switches' addresses end in that one's number on the
# chip, so that its BPDUs come from the switch's own address, and a neighbour would look for the switch behind a shut cable
CABLES = {"a-b": ("a.1", "b.1"), "b-c": ("c.2", "b.2"), "c-a": ("c.3", "a.3")}
PHYS = {"1": 4, "2": 5, "3": 6, "4": 7}		# front ports on the SWTG024AS
LEARNING, FORWARDING = 2, 3			# in MSTP_STATES, 2 bits a port
CHANGE, PROPOSAL, AGREEMENT = 0x01, 0x02, 0x40	# a BPDU's flags
STEPS = [("c-a",), (), ("a-b",), (), ("b-c",), (), ("c-a", "a-b"), ()]		# the cables that are out
# in a namespace: a line out for each BPDU at the interface, whether it leaves there, and its flags
EAR = """
import socket, sys, threading
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind((sys.argv[1], 3))
def hear():
    while True:
        f, a = s.recvfrom(2048)
        if f[:6].hex() == "0180c2000000":
            print(int(a[2] == socket.PACKET_OUTGOING), f[21], flush=True)
print("ready", flush=True)
threading.Thread(target=hear, daemon=True).start()
sys.stdin.read()
"""
# in a host's namespace: a broadcast every 20 ms, numbered, from an address that isn't the host's. For a line in, one frame to
# the address in it, if there is one, and a line out: the last frame's number, and what was heard since: whose, number, times
HOST = r"""
import socket, struct, sys, threading, time
me, sent, heard, lock = int(sys.argv[1]), 0, {}, threading.Lock()
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x88b5))
s.setsockopt(socket.SOL_SOCKET, 33, 1 << 24)	# SO_RCVBUFFORCE
s.bind(("eth0", 0x88b5))
def send(to):
    global sent
    with lock:
        sent += 1
        s.send((to + bytes([2, 0, 0, 0, 0, me]) + struct.pack(">HBI", 0x88b5, me, sent)).ljust(60, b"\0"))
        return sent
def hear():
    while True:
        f, a = s.recvfrom(2048)
        if a[2] != socket.PACKET_OUTGOING:
            with lock:
                k = struct.unpack(">BI", f[14:19])
                heard[k] = heard.get(k, 0) + 1
def talk():
    while True:
        send(b"\xff" * 6)
        time.sleep(0.02)
print("ready", flush=True)
threading.Thread(target=hear, daemon=True).start()
threading.Thread(target=talk, daemon=True).start()
for line in sys.stdin:
    n = send(bytes.fromhex(line)) if line.strip() else sent
    with lock:
        print(n, *(f"{h}/{k}/{c}" for (h, k), c in heard.items()), flush=True)
        heard.clear()
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


class There:
    """One of these programs, in a namespace"""
    def __init__(self, ns, program, arg):
        self.p = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", ns, sys.executable, "-c", program, str(arg)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.p.stdout.readline()

    def stop(self):
        self.p.stdin.close()
        self.p.wait()


class Ear(There):
    def __init__(self, ns, dev):
        super().__init__(ns, EAR, dev)
        self.heard = []
        threading.Thread(target=self.hear, daemon=True).start()

    def hear(self):
        for line in self.p.stdout:
            self.heard.append(tuple(map(int, line.split())))


class Host(There):
    def __init__(self, ns, no):
        super().__init__(ns, HOST, no)
        self.heard, self.last = collections.Counter(), collections.Counter()

    def ask(self, to=""):
        """Sends a frame to that address, if there is one. The number of the host's last frame"""
        print(to.replace(":", ""), file=self.p.stdin, flush=True)
        sent, *new = self.p.stdout.readline().split()
        for whose, number, times in (map(int, x.split("/")) for x in new):
            self.heard[whose, number] += times
            self.last[whose] = max(self.last[whose], number)
        return int(sent)


def asks(bpdus):
    """How often each end proposed again, and the other one had agreed since its last BPDU: the far end, and the one listened at"""
    again, agreed = [0, 0], [False, False]
    for near, flags in bpdus:
        again[near] += agreed[near] and bool(flags & PROPOSAL)
        agreed[near] = False
        if flags & AGREEMENT:
            agreed[not near] = True
    return again


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("ring: no passwordless sudo, skipped")
        return 0
    topo = {"switches": {"a": {}, "b": {}, "c": {}}, "links": [list(c) for c in CABLES.values()],
            "hosts": {h: {"port": f"{sw}.4", "ip": IP[h] + "/24"} for h, sw in HOSTS.items()}}
    net = Net(a.image, topo, a.rtlsim, prefix=f"g{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
    fw, ears, hosts, no, what = {}, {}, {}, {h: i for i, h in enumerate(HOSTS, 1)}, "the whole ring"
    out, single, late = (), set(), []		# the cables that are out, the hosts' frames for one alone, and the ends that waited

    def settings(net):		# before the cables carry anything: never a loop. A BPDU every second: a change is over sooner
        for sw in "abc":
            fw[sw] = fwcli.FwCli(fwcli.console_sender(net.labs[sw].console))
            fw[sw].config(f"ip {IP[sw]}", f"stp prio {PRIO[sw]}", "stp hello 1", "stp on")

    def shut():
        """The ends of the cables that are in, and the hosts' ports, that don't forward"""
        v = {sw: int(re.search(r"VAL: 0x([0-9a-f]+)", fw[sw].cmd("regget 5310"))[1], 16) for sw in "abc"}
        state = {e: v[e[0]] >> 2 * PHYS[e[2]] & 3 for e in ["a.4", "b.4", "c.4"] + [e for c in CABLES if c not in out for e in CABLES[c]]}
        late.extend(x for x in (f"{e} learned with {what}" for e in state if state[e] == LEARNING and e[2] != "4") if x not in late)
        return sorted(e for e in state if state[e] != FORWARDING)

    def rests():
        """Whether the spare cable is shut, at the end that has to be, and nothing else. Its other end may still ask"""
        return shut() in ([[]] if out else [["c.2"], ["b.2", "c.2"]])

    def over(since):
        """The last two BPDUs on each cable speak of no change, and came since then"""
        return all(len(e.heard) > since[c] + 1 and not any(f & CHANGE for _, f in e.heard[-2:]) for c, e in ears.items() if c not in out)

    def pairs():
        """The hosts and switches that a cable still joins: from a host, to all that it has to reach"""
        parts = ["a h1".split(), "b c h2 h3".split()] if len(out) > 1 else [list(IP)]
        return [(h, to) for p in parts for h in p if h in HOSTS for to in p if to != h]

    def talks():
        return [(h, to) for h, to in pairs() if to in HOSTS]

    def later(h, to, n):
        """Whether that host has got a later broadcast of the other's than its frame n: then n has come by now, or never will"""
        hosts[to].ask()
        return hosts[to].last[no[h]] > n

    def lost(since):
        """Which hosts missed a broadcast that another one has sent since then, or got it twice"""
        now = {h: hosts[h].ask() for h in hosts}
        until(lambda: all(later(h, to, now[h]) for h, to in talks()))
        times = {(h, to): [hosts[to].heard[no[h], n] for n in range(since[h] + 1, now[h] + 1) if (h, n) not in single] for h, to in talks()}
        return [f"{h} to {to}: {t.count(0)} lost, {len(t) - t.count(0) - t.count(1)} twice, of {len(t)}" for (h, to), t in times.items() if set(t) - {1}]

    def lookup(h, to):
        """For a way that doesn't work: at which port each switch has the one at its end"""
        at = {sw: re.search(r"port (\w+)", fw[sw].read("l2").get(f"state.l2.{mac[to]}/1", "port unknown"))[1] for sw in "abc"}
        return f"{h} to {to}, which is at {', '.join(f'{sw}.{p}' for sw, p in at.items())}"

    def unseen():
        """The hosts that a frame for them alone doesn't get to"""
        missed = []
        for h, to in talks():
            n = hosts[h].ask(mac[to])
            single.add((h, n))
            until(lambda: later(h, to, n))
            if not hosts[to].heard[no[h], n]:
                missed.append(lookup(h, to))
        return missed

    def unreached():
        """Who doesn't answer a ping: all are asked at once, and again, since a switch that doesn't know the host asks for it first"""
        ping = ["ping", "-q", "-c", "1", "-i", "0.5", "-w", "10"]
        asked = [(h, to, subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", net.host_ns(h), *ping, IP[to]], stdout=subprocess.DEVNULL))
                 for h, to in pairs()]
        return [lookup(h, to) for h, to, p in asked if p.wait()]

    def comes_to_rest(begun=None):
        t = time.monotonic()
        rest = until(rests)
        check(rest, f"{what}: after {time.monotonic() - t:.1f} s {', '.join(shut()) or 'no end'} is shut")
        if rest:
            heard = {c: len(e.heard) for c, e in ears.items()}
            until(lambda: over(heard) and rests())
        now = {h: hosts[h].ask() for h in hosts}
        frames = unseen()
        once = lost(begun or now)
        check(not once, f"  each broadcast gets to each other host once {once or ''}")
        check(not frames, f"  a frame for a silent host arrives {frames or ''}")
        alone = unreached()
        check(not alone, f"  each host reaches the other hosts and the switches {alone or ''}")
        until(lambda: shut() == ([] if out else ["c.2"]))
        return rest

    try:
        net.start(ready=PROMPT, after_boot=settings)
        mac = {sw: boot_mac(net.labs[sw].console) for sw in "abc"}
        mac.update({h: re.search(r"link/ether ([0-9a-f:]+)", net.sh(h, "ip", "link", "show", "eth0").stdout)[1] for h in HOSTS})
        for h in HOSTS:		# nobody has to ask for an address: a host is silent but for its answers
            for to in IP:
                if to != h:
                    net.sh(h, "ip", "neigh", "replace", IP[to], "lladdr", mac[to], "dev", "eth0", "nud", "permanent", check=True)
        ears.update({c: Ear(net.labs[e[0]].ns, net.cables[e]) for c, (_, e) in CABLES.items()})
        hosts.update({h: Host(net.host_ns(h), no[h]) for h in HOSTS})
        if not comes_to_rest():
            return 1
        for cables in STEPS:
            what = f"{' and '.join(cables or out)} {'pulled' if cables else 'back'}"
            begun, heard = {h: hosts[h].ask() for h in hosts}, {c: len(e.heard) for c, e in ears.items()}
            for c in cables or out:
                net.link(CABLES[c][0], not cables)
            out = cables
            comes_to_rest(begun if what[:3] == "b-c" else None)
            for c, e in ears.items():
                late += [f"{end} asked {n} times more with {what}" for end, n in zip(CABLES[c], asks(e.heard[heard[c]:])) if n > 2]
        own = {h: [n for (whose, n) in hosts[h].heard if whose == no[h]] for h in hosts}
        check(not any(own.values()), f"no broadcast ever came back to its sender: {', '.join(f'{len(n)} to {h}' for h, n in own.items())}")
        check(not late, f"an end that is to open does so at once {late or ''}")
    finally:
        for x in (*ears.values(), *hosts.values()):		# before their interfaces go
            x.stop()
        net.stop()
    print("test_ring: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

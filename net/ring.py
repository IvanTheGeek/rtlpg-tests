"""ring.py - three switches in a ring, for the tests net/test_ring*.py.

Switches a, b and c (tools/rtlswitch.py Net), a cable between each two of them, and a host on each one's front port 4, that sends a
broadcast every 20 ms. An ear at each cable hears spanning tree's BPDUs, in both directions. In the place of a switch there can be a
bridge of Open vSwitch with a rapid spanning tree of its own, as a switch of another maker.
"""
import collections, functools, os, re, subprocess, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
import fwcli
from console import PROMPT, boot_mac
from waits import until

IP = {"a": "192.168.2.2", "b": "192.168.2.3", "c": "192.168.2.4", "d": "192.168.2.5",
      "h1": "192.168.2.11", "h2": "192.168.2.12", "h3": "192.168.2.13"}
HOSTS = {"h1": "a", "h2": "b", "h3": "c"}
NO = {h: i for i, h in enumerate(HOSTS, 1)}	# a host's number, in its frames
# The end to pull, and the one to listen at. None is front port 4: these switches' addresses end in that one's number on the
# chip, so that its BPDUs come from the switch's own address, and a neighbour would look for the switch behind a shut cable
CABLES = {"a-b": ("a.1", "b.1"), "b-c": ("c.2", "b.2"), "c-a": ("c.3", "a.3")}
PHYS = {"1": 4, "2": 5, "3": 6, "4": 7}		# front ports on the SWTG024AS
LEARNING, FORWARDING = 2, 3			# in MSTP_STATES, 2 bits a port
PACE = 0.02					# seconds from a host's broadcast to the next one
FEW = 25					# of a host's broadcasts, half a second's, that no_loop() lets pass
TWICE = 2					# as often as one may come back to it: once by each way around the ring
SHUT_FIRST = os.path.exists(os.path.join(paths.OVS, "tests/ofp/test_shut_port.py"))	# a port is shut before anybody hears of it
# in a namespace: a line out for each BPDU at the interface, whether it leaves there, its flags and the root that it names
EAR = """
import socket, sys, threading
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind((sys.argv[1], 3))
def hear():
    while True:
        try:
            f, a = s.recvfrom(2048)
        except OSError:				# once, when the cable is pulled at this end
            continue
        if f[:6].hex() == "0180c2000000":
            print(int(a[2] == socket.PACKET_OUTGOING), f[21], int.from_bytes(f[22:30], "big"), flush=True)
print("ready", flush=True)
threading.Thread(target=hear, daemon=True).start()
sys.stdin.read()
"""
# in a host's namespace: a broadcast every 20 ms, numbered, from an address that isn't the host's. For a line in, one frame to
# the address in it, if there is one, and a line out: the last frame's number, and what was heard since: whose, number, times
HOST = r"""
import socket, struct, sys, threading, time
me, pace, sent, heard, lock = int(sys.argv[1]), float(sys.argv[2]), 0, {}, threading.Lock()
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
        time.sleep(pace)
print("ready", flush=True)
threading.Thread(target=hear, daemon=True).start()
threading.Thread(target=talk, daemon=True).start()
for line in sys.stdin:
    n = send(bytes.fromhex(line)) if line.strip() else sent
    with lock:
        print(n, *(f"{h}/{k}/{c}" for (h, k), c in heard.items()), flush=True)
        heard.clear()
"""


class There:
    """One of these programs, in a namespace"""
    def __init__(self, ns, program, *args):
        self.p = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", ns, sys.executable, "-c", program, *map(str, args)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.p.stdout.readline()

    def stop(self):
        self.p.stdin.close()
        self.p.wait()


class Ear(There):
    """The BPDUs at one end of a cable: whether each leaves there, its flags, the root that it names and when it came"""
    def __init__(self, ns, dev):
        super().__init__(ns, EAR, dev)
        self.heard = []
        threading.Thread(target=self.hear, daemon=True).start()

    def hear(self):
        for line in self.p.stdout:
            self.heard.append((*map(int, line.split()), time.monotonic()))


class Host(There):
    def __init__(self, ns, no):
        super().__init__(ns, HOST, no, PACE)
        self.heard, self.last = collections.Counter(), collections.Counter()

    def ask(self, to=""):
        """Sends a frame to that address, if there is one. The number of the host's last frame"""
        print(to.replace(":", ""), file=self.p.stdin, flush=True)
        sent, *new = self.p.stdout.readline().split()
        for whose, number, times in (map(int, x.split("/")) for x in new):
            self.heard[whose, number] += times
            self.last[whose] = max(self.last[whose], number)
        return int(sent)


def own_tree(lab, prio, mac):
    """In the place of a simulated switch, its bridge alone, with Open vSwitch's own rapid spanning tree. A cable costs what it does for the
    firmware at 1G"""
    lab.console.close()
    args = ["set", "bridge", lab.name, "fail_mode=standalone", "rstp_enable=true", f"other_config:rstp-priority={prio << 12}", f"other_config:hwaddr={mac}"]
    for no, port in enumerate(lab.ovs.vsctl("list-ports", lab.name).split(), 1):
        args += ["--", "set", "port", port, "other_config:rstp-path-cost=20000", f"other_config:rstp-port-num={no}"]
    lab.ovs.vsctl(*args)


class Ring:
    def __init__(self, image, rtlsim, more=(), bridges=None):
        """more: cables from the ring to further switches, each by its two ends. bridges: the places where there is a bridge with a spanning
        tree of its own, and its priority, from 0 to 15 as the firmware has it"""
        cables, self.bridges = [*CABLES.values(), *more], bridges or {}
        self.net = Net(image, {"switches": {end[0]: {} for c in cables for end in sorted(c)}, "links": [list(c) for c in cables],
                               "hosts": {h: {"port": f"{sw}.4", "ip": IP[h] + "/24"} for h, sw in HOSTS.items()}},
                       rtlsim, prefix=f"g{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
        self.fw, self.ears, self.hosts, self.mac = {}, {}, {}, {}
        self.out, self.single = (), set()		# the cables that are out, and the hosts' frames for one alone

    def start(self, settings):
        """settings: types the switches' lines, before the cables carry anything: never a loop"""
        def after_boot(net):
            self.fw = {sw: fwcli.FwCli(fwcli.console_sender(lab.console)) for sw, lab in net.labs.items() if sw not in self.bridges}
            for no, (sw, prio) in enumerate(self.bridges.items(), 1):
                self.mac[sw] = f"02:00:00:00:01:{no:02x}"
                net.labs[sw].attach = functools.partial(own_tree, net.labs[sw], prio, self.mac[sw])
            settings()
        self.net.start(ready=PROMPT, after_boot=after_boot)
        self.mac.update({sw: boot_mac(self.net.labs[sw].console) for sw in self.fw})
        self.mac.update({h: re.search(r"link/ether ([0-9a-f:]+)", self.net.sh(h, "ip", "link", "show", "eth0").stdout)[1] for h in HOSTS})
        for h in HOSTS:		# nobody has to ask for an address: a host is silent but for its answers
            for to in self.mac:
                if to != h:
                    self.net.sh(h, "ip", "neigh", "replace", IP[to], "lladdr", self.mac[to], "dev", "eth0", "nud", "permanent", check=True)
        self.ears.update({c: Ear(self.net.labs[e[0]].ns, self.net.cables[e]) for c, (_, e) in CABLES.items()})
        self.hosts.update({h: Host(self.net.host_ns(h), NO[h]) for h in HOSTS})

    def stop(self):
        for x in (*self.ears.values(), *self.hosts.values()):		# before their interfaces go
            x.stop()
        self.net.stop()

    def priority(self, sw, prio):
        """Another priority for a bridge with a spanning tree of its own"""
        lab = self.net.labs[sw]
        lab.ovs.vsctl("set", "bridge", lab.name, f"other_config:rstp-priority={prio << 12}")

    def states(self):
        """The state of each end of the cables that are in, and of the hosts' ports, at the simulated switches"""
        v = {sw: int(re.search(r"VAL: 0x([0-9a-f]+)", self.fw[sw].cmd("regget 5310"))[1], 16) for sw in "abc" if sw in self.fw}
        return {e: v[e[0]] >> 2 * PHYS[e[2]] & 3 for e in ["a.4", "b.4", "c.4"] + [e for c in CABLES if c not in self.out for e in CABLES[c]] if e[0] in v}

    def pairs(self):
        """The hosts and switches that a cable still joins: from a host, to all that it has to reach"""
        parts = ["a h1".split(), "b c h2 h3".split()] if len(self.out) > 1 else [["a", "b", "c", *HOSTS]]
        return [(h, to) for p in parts for h in p if h in HOSTS for to in p if to != h]

    def talks(self):
        return [(h, to) for h, to in self.pairs() if to in HOSTS]

    def now(self):
        """The number of each host's last frame"""
        return {h: self.hosts[h].ask() for h in self.hosts}

    def later(self, h, to, n):
        """Whether that host has got a later broadcast of the other's than its frame n: then n has come by now, or never will"""
        self.hosts[to].ask()
        return self.hosts[to].last[NO[h]] > n

    def times(self, since):
        """How often each of a host's broadcasts since then has got to another one, for each two of them"""
        now = self.now()
        until(lambda: all(self.later(h, to, now[h]) for h, to in self.talks()))
        return {(h, to): [self.hosts[to].heard[NO[h], n] for n in range(since[h] + 1, now[h] + 1) if (h, n) not in self.single]
                for h, to in self.talks()}

    def no_loop(self, since=None, after_one=False):
        """Whether there was no loop since then, and a line that says so. after_one: there was one just before, whose last frames don't count.
        In a loop a broadcast comes back to its sender again and again. One that comes back once was held by a switch that stood still, on
        a busy machine, until another way was open: half a second's may. An rtlsim without shut-first, or a bridge with a spanning tree
        of its own, can also make a loop for some ms: Open vSwitch waits 5 ms from one change of its rules to the next, so a port that was
        just shut can let frames through until another one is open. There a few may come back again and again, too"""
        self.now()		# asks the hosts what they have heard
        back = {h: [t for (whose, n), t in self.hosts[h].heard.items() if whose == NO[h] and n > (since[h] if since else 0)] for h in self.hosts}
        most = max(map(max, filter(None, back.values())), default=0)
        ok = max(map(len, back.values())) <= FEW and (most <= TWICE or after_one or bool(self.bridges) or not SHUT_FIRST)
        return ok, (f"no loop: broadcasts that came back to their sender: {', '.join(f'{len(times)} to {h}' for h, times in back.items())}"
                     + (f", one of them {most} times" if most > 1 else ""))

    def longest(self, since):
        """The longest that a host did without another one's broadcasts since then, in seconds, and who without whose"""
        gaps = {}
        for (h, to), times in self.times(since).items():
            row = gaps[f"{to} without {h}"] = 0
            for n in times:
                row = 0 if n else row + 1
                gaps[f"{to} without {h}"] = max(gaps[f"{to} without {h}"], row * PACE)
        who = max(gaps, key=gaps.get)
        return gaps[who], who

    def odd(self):
        """Who gets another host's broadcasts of the next moment less or more than once, and how often"""
        now = self.now()
        until(lambda: min(n - now[h] for h, n in self.now().items()) > 20)
        return {f"{h} to {to}": sorted(set(n)) for (h, to), n in self.times(now).items() if set(n) != {1}}

    def lookup(self, h, to):
        """For a way that doesn't work: at which port each switch has the one at its end"""
        at = {sw: re.search(r"port (\w+)", self.fw[sw].read("l2").get(f"state.l2.{self.mac[to]}/1", "port unknown"))[1] for sw in "abc"}
        return f"{h} to {to}, which is at {', '.join(f'{sw}.{p}' for sw, p in at.items())}"

    def unseen(self):
        """The hosts that a frame for them alone doesn't get to"""
        missed = []
        for h, to in self.talks():
            n = self.hosts[h].ask(self.mac[to])
            self.single.add((h, n))
            until(lambda: self.later(h, to, n))
            if not self.hosts[to].heard[NO[h], n]:
                missed.append(self.lookup(h, to))
        return missed

    def unreached(self):
        """Who doesn't answer a ping: all are asked at once, and again, since a switch that doesn't know the host asks for it first"""
        ping = ["ping", "-q", "-c", "1", "-i", "0.5", "-w", "10"]
        asked = [(h, to, subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", self.net.host_ns(h), *ping, IP[to]], stdout=subprocess.DEVNULL))
                 for h, to in self.pairs()]
        return [self.lookup(h, to) for h, to, p in asked if p.wait()]

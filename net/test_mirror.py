#!/usr/bin/env python3
"""test_mirror.py - port mirroring: what the mirror port gets, with traffic.

    net/test_mirror.py IMAGE [--rtlsim build/rtlsim]

One switch, hosts A, B, M, R and S on its front ports 1 to 4 and 6
(tools/rtlswitch.py Net). The firmware's CLI (lib/fwcli.py) has port 3, M's,
get a copy of what other ports receive or send. The hosts send single frames
and tell what comes to them, and with which VLAN tag:

- CHIP, TAGGED and GROUP have what an RTL8372 did with 207 frames between three
  of its ports: with either direction copied or both, from a port that may not
  send to the mirror port, with one of them blocked, learning or disabled, with
  the VLAN tagged on one and not on the other, and with two of them a LAG. Here
  they have to go the same ways;
- of two copied ports that send a frame, one with a tag and one without, the
  copy looks as the one with the chip's lower number sends it, as there. On this
  board that is port 6 before all others;
- a copy is the whole frame as it came in, with its priority, or a second tag;
- what the port's rate limit or storm control drops isn't copied, nor what goes
  out of a LAG's other port, nor what a port without a cable would have sent;
  and the mirror port's own rate limit drops copies after the first 64 KB, but
  none of as many frames that are for this port itself;
- the mirror port hears a ping of the switch both ways, each frame once, and
  all of a TCP connection between two hosts;
- a neighbour's loop probe is copied, too, while the switch looks for loops;
- with the mirror off, all is as before;
- a restart forgets a mirror and a VLAN that nobody saved.
Needs sudo; skipped without it.
"""
import argparse, json, os, re, struct, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import DEFAULT_BOARD, Net
import fwcli
from console import PROMPT
from waits import settled, until

SW_IP = "192.168.2.2"
PORT = {"A": 1, "B": 2, "M": 3, "R": 4, "S": 6}		# front ports
MAC = {**{h: bytes((2, 0, 0, 0, 0xee, n)) for h, n in PORT.items()}, "B2": bytes((2, 0, 0, 0, 0xee, 0x22)), "nobody": bytes((2, 0, 0, 0, 0xee, 0x99)),
       "all": b"\xff" * 6, "LACP": bytes.fromhex("0180c2000002")}		# B2 is behind port 2, too
DISABLED, BLOCKING, LEARNING = range(3)
SETUPS = [("no mirror", ["mirror off"], {}), ("what B receives", ["mirror 3 2r"], {}), ("what B sends", ["mirror 3 2t"], {}), ("all that A and B do", ["mirror 3 1 2"], {}),
          ("all that B does, which may not send to M", ["mirror 3 2", "isolate 2 1"], {}), ("the same, M learning", ["isolate 2 off"], {"M": LEARNING}),
          ("the same, B blocked", [], {"B": BLOCKING}), ("the same, M blocked", [], {"M": BLOCKING}), ("the same, M disabled", [], {"M": DISABLED})]
# a frame: from whom, for whom, and its tag; and for each of the set-ups, who gets it, and with which tag
CHIP = """
A B      -    B    B       B,M  B,M     B,M  B  -     B  B
A all    -    B,M  B,M     B,M  B,M     B,M  B  M     B  B
A B      1    B    B       B,M  B,M     B,M  B  -     B  B
A all    1    B,M  B,M     B,M  B,M     B,M  B  M     B  B
B A      -    A    A,M     A    A,M     A    A  M     A  A
B all    -    A,M  A,M     A,M  A,M     A    A  M     A  A
B nobody -    A,M  A,M     A,M  A,M     A    A  M     A  A
B B2     -    -    M       -    M       -    -  M     -  -
B A      1    A    A,M:1   A    A,M     A    A  M:1   A  A
B A      99   -    M:99    -    M:99    -    -  M:99  -  -
B all    1    A,M  A,M     A,M  A,M     A    A  M:1   A  A
B LACP   -    -    M       -    M       -    -  M     -  -
B switch -    -    M       -    M       -    -  M     -  -
M A      -    A    A       A    A       A    -  A     -  -
M all    -    A,B  A,B     A,B  A,B     A,B  -  A     -  -"""
# the same for VLAN 10, which A has with a tag. All that B does is copied
TAGGED_SETUPS = [("VLAN 10 on A and B, tagged", ["mirror 3 2", "vlan 10 1t 2t"], {}), ("... and on M without a tag", ["vlan 10 1t 2t 3"], {}), ("... on M with a tag, and on B without", ["vlan 10 1t 2 3t"], {})]
TAGGED = """
A B      10   B:10,M:10  B:10,M:10  B,M
A all    10   B:10,M:10  B:10,M     B,M:10
B A      10   A:10,M:10  A:10,M:10  A:10,M:10
B all    10   A:10,M:10  A:10,M     A:10,M:10"""
# and with ports 2 and 3 a LAG: what is for it leaves by one of the two, here as Open vSwitch picks it, B's or M's
GROUP_SETUPS = [("ports 2 and 3 a LAG, no mirror", ["mirror off", "lag 1 2 3"], {}), ("... what B receives", ["mirror 3 2r"], {}), ("... what M receives, copied to B", ["mirror 2 3r"], {}),
                ("... what A receives", ["mirror 3 1r"], {})]
GROUP = """
A B      -    B|M  B|M    B|M  B,M|M
A all    -    B|M  B|M    B|M  B,M|M
A B      1    B|M  B|M    B|M  B,M:1|M
A all    1    B|M  B|M    B|M  B,M:1|M
B A      -    A    A,M    A    A
B all    -    A    A,M    A    A
B nobody -    A    A,M    A    A
B B2     -    -    M      -    -
B A      1    A    A,M:1  A    A
B A      99   -    M:99   -    -
B all    1    A    A,M:1  A    A
B LACP   -    -    M      -    -
B switch -    -    M      -    -
M A      -    A    A      A,B  A
M all    -    A    A      A,B  A"""
failures = 0
# In a host's namespace: a line in, a line out. ["send", frames], or ["got", 0]: what came in since the last time, each frame
# with its tag where it was, which the kernel has taken off
HOST = """
import json, socket, struct, sys
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.setsockopt(socket.SOL_SOCKET, 33, 1 << 25)	# SO_RCVBUFFORCE
s.setsockopt(263, 8, 1)		# PACKET_AUXDATA
s.bind(("eth0", 3))
print("ready", flush=True)
for line in sys.stdin:
    what, frames = json.loads(line)
    got = []
    if what == "send":
        for f in frames:
            s.send(bytes.fromhex(f))
    while what == "got":
        try:
            f, more, _, how = s.recvmsg(65536, 256, socket.MSG_DONTWAIT)
        except BlockingIOError:
            break
        except OSError:		# once, when the cable is pulled
            continue
        status, _, _, _, _, tci, _ = struct.unpack("IIIHHHH", more[0][2][:20])
        if how[2] != 4:		# not one that this host sends
            got.append((f[:12] + (struct.pack("!HH", 0x8100, tci) if status & 0x10 else b"") + f[12:]).hex())
    print(json.dumps(got), flush=True)
"""
RECEIVE = """
import socket
s = socket.create_server(("", 5001))
print("ready", flush=True)
c, _ = s.accept()
n = 0
while d := c.recv(65536):
    n += len(d)
c.sendall(b"%d" % n)
"""
SEND = """
import socket, sys
s = socket.create_connection((sys.argv[1], 5001), 60)
s.sendall(bytes(range(256)) * 4096)
s.shutdown(socket.SHUT_WR)
print(s.recv(100).decode())
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def tag(vid, priority=0):
    return struct.pack("!HH", 0x8100, priority << 13 | vid)


class Bench:
    def __init__(self, a):
        self.net = Net(a.image, {"switches": {"s": {}}, "hosts": {h: {"port": f"s.{n}", "ip": f"192.168.2.1{n}/24"} for h, n in PORT.items()}},
                       a.rtlsim, prefix=f"i{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
        self.phys = {p["front"]: p["phys"] for p in json.load(open(DEFAULT_BOARD))["ports"]}
        self.hosts, self.n, self.patience = {}, 0, 60

    def start(self):
        self.net.start(ready=PROMPT)
        self.fw = fwcli.FwCli(fwcli.console_sender(self.net.labs["s"].console))
        self.fw.config(f"ip {SW_IP}")
        for h in PORT:
            self.in_force(h)
            self.hosts[h] = self.python(h, HOST, stdin=subprocess.PIPE)
        for p in self.hosts.values():
            p.stdout.readline()

    def stop(self):
        for p in self.hosts.values():
            p.stdin.close()
            p.wait(60)
        self.net.stop()

    def in_force(self, host="R"):
        """Open vSwitch has all settings, and the host's port a link"""
        settled(self.net.labs["s"], self.net.host_ns(host), SW_IP)

    def config(self, *old):
        self.fw.config(*old)
        self.in_force()

    def python(self, host, script, *args, **how):
        return subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", self.net.host_ns(host), sys.executable, "-c", script, *args],
                                stdout=subprocess.PIPE, text=True, **how)

    def tell(self, host, what, frames=()):
        p = self.hosts[host]
        p.stdin.write(json.dumps([what, [f.hex() for f in frames]]) + "\n")
        p.stdin.flush()
        return [bytes.fromhex(f) for f in json.loads(p.stdout.readline())]

    def got(self):
        """{host: the frames that came to it since the last time}"""
        return {h: self.tell(h, "got") for h in self.hosts}

    def all_of_it(self):
        """What got() says when all that was sent has come: so has a frame of R's for A, and another that was sent after that. In
        VLAN 1 no limit or state holds them up"""
        out = {h: [] for h in self.hosts}
        for n in b"12":
            last = (MAC["A"] + MAC["R"] + b"\x88\xb6last" + self.n.to_bytes(4, "big") + bytes((n,))).ljust(60, b"\0")
            self.tell("R", "send", [last])
            end = time.monotonic() + self.patience
            while last not in out["A"] and time.monotonic() < end:
                for h, frames in self.got().items():
                    out[h] += frames
        return out

    def hello(self, vid=None):
        """Every host says something, so the switch knows where it is. In VLAN 10 there are only A and B"""
        self.send(*(("B" if h == "B2" else h, self.frame(h, "all", tag(vid) if vid else b"")) for h in ("A", "B", "B2", "M")[:2 if vid else 4]))

    def frame(self, frm, to, tags=b"", size=60):
        """A frame that there is only once, and its number"""
        self.n += 1
        return (MAC[to] + MAC[frm] + tags + b"\x88\xb6mirror" + self.n.to_bytes(4, "big")).ljust(size + len(tags), b"\0")

    def send(self, *frames, wait=0.15):
        """[(from whom, frame)]: for each, [(who gets it, how it looks there)], after that time"""
        for h, f in frames:
            self.tell(h, "send", [f])
        time.sleep(wait)
        got = self.got()
        number = lambda f: f[i:i + 10] if (i := f.find(b"mirror")) > 0 else None
        return [[(h, g) for h in got for g in got[h] if number(g) == number(f)] for _, f in frames]

    def cable(self, host, up):
        """Puts a host's cable in, or pulls it, and waits until the firmware's "<new link: S9..S0, was ...>" line has the port so
        (a speed digit per physical port, 0 for down): the older firmware loses what is typed while it prints that"""
        c, port = self.net.labs["s"].console, self.phys[str(PORT[host])]
        start, end = len(c.log), time.time() + self.patience
        self.net.sh(host, "ip", "link", "set", "eth0", "up" if up else "down", check=True)
        while time.time() < end:
            c.expect(b">\n", 0.5)
            if any((m[1][9 - port:10 - port] != b"0") == up for m in re.finditer(rb"<new link: ([0-9a-f]{10}), was [0-9a-f]+>\n", c.log[start:])):
                return

    def states(self, states):
        """The ports' states in spanning tree, as the firmware sets them. The others forward"""
        v = 0xfffff
        for h, s in states.items():
            at = 2 * self.phys[str(PORT[h])]
            v = v & ~(3 << at) | s << at
        self.fw.send(f"regset 5310 {v:08x}")

    def until(self, right, frames):
        """Sends these frames until they go where they should, for a minute at most: a setting takes a moment, and so do the frames
        on a busy machine, so they get twice as long each time. Once some never did, the next ones get 1 s"""
        end, wait = time.time() + self.patience, 0.15
        while True:
            got = self.send(*frames(), wait=wait)
            if right(got):
                return got
            if time.time() > end:
                self.patience = 1
                return got
            wait = min(2 * wait, 5, self.patience)


def where(got):
    """The hosts that a frame got to, each with its tag there"""
    def look(f):
        v = int.from_bytes(f[14:16], "big")
        return "" if f[12:14] != b"\x81\0" else f":{v & 0xfff}" + (f" priority {v >> 13}" if v >> 13 else "")
    return ",".join(sorted(h + look(f) for h, f in got)) or "-"


def as_the_chip(b, setups, table, vid=None):
    rows = [r.split() for r in table.strip().split("\n")]
    for i, (name, settings, states) in enumerate(setups):
        if settings:
            b.fw.config(*settings)
        if not i:
            b.in_force()
            b.hello(vid)
        b.states(states)
        want = [r[3 + i] for r in rows]
        frames = lambda: [(frm, b.frame(frm, to, b"" if t == "-" else tag(int(t)))) for frm, to, t, *_ in rows]
        three = lambda got: [where([x for x in g if x[0] in "ABM"]) for g in got]		# the chip had cables on three ports
        got = three(b.until(lambda got: all(g in w.split("|") for g, w in zip(three(got), want)), frames))
        wrong = [f"{' '.join(r[:3])}: {g}, not {w}" for r, g, w in zip(rows, got, want) if g not in w.split("|")]
        check(not wrong, f"{name}: {len(rows)} frames get where the chip has them {wrong or ''}")
    b.states({})


def whole_frames(b):
    b.fw.config("mirror 3 2r", "vlan 10 1t 2t")
    frames = lambda: [("B", b.frame("B", "A", t, size)) for t, size in ((b"", 60), (b"", 1514), (tag(1, 5), 60), (tag(0, 3), 60), (tag(10, 7), 1514), (tag(10) + tag(5, 1), 200))]
    sent = []

    def fresh():
        sent[:] = frames()
        return sent
    copies = lambda got: [[f for h, f in g if h == "M"] for g in got]
    got = b.until(lambda got: copies(got) == [[f] for _, f in sent], fresh)
    check(copies(got) == [[f] for _, f in sent], f"a copy of what comes in is that frame, byte for byte, with its priority or a second tag: at A {[where([x for x in g if x[0] == 'A']) for g in got]}")
    b.fw.config("mirror 3 2t")
    frames = lambda: [("A", b.frame("A", "B", tag(v, 5))) for v in (1, 10)]
    got = b.until(lambda got: all(len(g) == 2 and g[0][1] == g[1][1] for g in got), frames)
    got = [where(g) for g in got]
    check(got == ["B,M", "B:10 priority 5,M:10 priority 5"], f"and a copy of what goes out is as it leaves there {got}")


def two_copied_ports(b):
    """A's broadcast in VLAN 10 leaves by B's port and another one, by one of them with a tag"""
    chip = lambda h: b.phys[str(PORT[h])]
    for other in "R", "S":
        b.fw.config(f"mirror 3 2t {PORT[other]}t")
        lower, higher = sorted(("B", other), key=chip)
        for tagged in ("B", other):
            b.fw.config("vlan 10 1t " + " ".join(f"{PORT[h]}{'t' if h == tagged else ''}" for h in ("B", other)))
            looks = lambda who, as_whom: who + (":10" if as_whom == tagged else "")
            for up, whose in ((True, lower), (False, higher)):
                if not up:
                    b.cable(lower, False)
                want = ",".join(sorted([*(looks(h, h) for h in (lower, higher) if up or h == higher), looks("M", whose)]))
                got = where(b.until(lambda got: where(got[0]) == want, lambda: [("A", b.frame("A", "all", tag(10)))])[0])
                check(got == want, f"ports 2 and {PORT[other]} send A's broadcast, port {PORT[tagged]} with a tag, and both are copied: as port {PORT[whose]} sends it, "
                      f"{f'the chip has it as {chip(lower)} and the other as {chip(higher)}' if up else f'when the cable in port {PORT[lower]} is pulled'} {got}")
            b.cable(lower, True)
    b.fw.config("vlan 10 d")


def a_lag_and_the_mirror(b):
    as_the_chip(b, GROUP_SETUPS, GROUP)
    got = [where(g) for g in b.until(lambda got: {where(g) for g in got} == {"B,M", "M"}, lambda: from_32(b, b""))]
    n = {w: got.count(w) for w in sorted(set(got))}
    check(set(n) == {"B,M", "M"}, f"of 32 frames for the LAG, what leaves by B's port is copied to M, and M has the others anyway, once {n}")
    b.fw.config("lag 1 d")


def from_32(b, tags):
    """Frames from 32 senders at A for B, or with a tag for all: a LAG's ports share them"""
    out = []
    for i in range(32):
        f = bytearray(b.frame("A", "all" if tags else "B", tags))
        f[10:12] = 0xdd, i
        out.append(("A", bytes(f)))
    return out


def what_there_is_no_copy_of(b):
    def at_once(n, to, *settings, tags=tag(10)):
        """B sends so many frames in a few hundredths of a second: which of them get to A, which to M, and how many ms it took
        until all had. Not all in one go, since Open vSwitch's socket for a port holds some 90 of them"""
        b.config("mirror 3 2r", *settings)
        time.sleep(0.5)		# until there is room for 64 KB
        b.got()
        start = time.monotonic()
        for i in range(0, n, 30):
            b.tell("B", "send", [b.frame("B", to, tags, 1000) for _ in range(min(30, n - i))])
            time.sleep(0.01)
        got = b.all_of_it()
        ms = (time.monotonic() - start) * 1000
        return *({f[at:at + 10] for f in got[h] if (at := f.find(b"mirror")) > 0} for h in "AM"), ms
    b.fw.config("vlan 10 1t 2t")
    for _ in range(20):		# on a busy machine it takes longer, and the limit lets more through meanwhile
        a, m, ms = at_once(300, "A", "bw in 2 0400", "bw in 2 drop")
        if ms < 200:
            break
    check(0 < len(a) < 200 and m == a, f"B may send 1 Mbit/s: of 300 frames at once {len(a)} get to A, and M has copies of the same {len(m)}")
    a, m, _ = at_once(200, "all", "bw in 2 off", "storm 2 bcast 10 pps")
    check(0 < len(a) < 100 and m == a, f"B may send 10 broadcasts a second: of 200 at once {len(a)} get to A, and M has copies of the same {len(m)}")
    for _ in range(20):		# some may get lost, too, before Open vSwitch has them
        a, m, ms = at_once(150, "A", "storm 2 bcast off", "bw out 3 1400")
        if len(a) == 150 and ms < 100:
            break
    check(len(a) == 150 and 65 <= len(m) <= 67 + ms * 0.64 and m < a,
          f"M's port may send 5120 kbit/s: of 150 frames of 1,000 bytes at once {len(a)} get to A, and M has copies of {len(m)}, 65 are 64 KB")
    for _ in range(20):
        _, m, _ = at_once(150, "M", tags=b"")
        if len(m) == 150:
            break
    check(len(m) == 150, f"... but what is for M itself is no copy, and a switch has it wait: of 150 that B sends to M {len(m)} get there")
    b.fw.config("bw out 3 off", "mirror 3 2t")
    frames = lambda: [("A", b.frame("A", "all", tag(10)))]
    for up, want in ((None, "B:10,M:10"), (False, "-"), (True, "B:10,M:10")):
        if up is not None:
            b.cable("B", up)
        got = where(b.until(lambda got: where(got[0]) == want, frames)[0])
        check(got == want, f"B's cable is {'pulled' if up is False else 'in'}: A's broadcast in VLAN 10, which M isn't in, gets to {got}")
    b.fw.config("lag 1 2 4", "vlan 10 1t 2t 4t")
    got = [where(g) for g in b.until(lambda got: {where(g) for g in got} == {"B:10,M:10", "R:10"}, lambda: from_32(b, tag(10)))]
    n = {w: got.count(w) for w in sorted(set(got))}
    check(set(n) == {"B:10,M:10", "R:10"}, f"B and R are a LAG, and what B sends is copied: of 32 broadcasts, those that leave by its port {n}")
    b.fw.config("lag 1 d", "vlan 10 d")


def conversations(b):
    b.config("mirror 3 1")
    b.got()
    ok = b.net.sh("A", "ping", "-c", "3", "-i", "0.2", "-W", "10", SW_IP).returncode == 0
    b.in_force()		# the switch has answered R, after A
    seen = [f[34] for f in b.all_of_it()["M"] if f[12:14] == b"\x08\0" and f[23] == 1]		# the ICMP type of each
    check(ok and sorted(seen) == [0, 0, 0, 8, 8, 8], f"A pings the switch 3 times: M has {seen.count(8)} requests and {seen.count(0)} answers")
    b.config("mirror 3 2")
    p = b.python("B", RECEIVE)
    p.stdout.readline()
    b.got()
    n = int(b.net.sh("A", sys.executable, "-c", SEND, "192.168.2.12", check=True, timeout=120).stdout)
    p.communicate()
    first, data, answers = 0, bytearray(1 << 20), 0
    for f in b.all_of_it()["M"]:
        if f[12:14] != b"\x08\0" or f[23] != 6:
            continue
        frm, to, seq = struct.unpack("!HHI", f[34:42])
        if to == 5001 and f[47] & 2:		# the first of A's
            first = seq + 1
        elif to == 5001:
            d, at = f[34 + (f[46] >> 4) * 4:14 + int.from_bytes(f[16:18], "big")], (seq - first) % 2 ** 32
            data[at:at + len(d)] = d
        answers += frm == 5001
    right = sum(x == i % 256 for i, x in enumerate(data))
    check(n == right == len(data) == 1 << 20 and answers, f"A sends B 1 MB by TCP: M has {right} of its {n} bytes, and {'some' if answers else 'none'} of B's answers")


def loop_probes(b):
    b.fw.config("loop on")
    m = re.search(r"VAL: 0x([0-9a-f]+)", b.fw.send("regget 106c"))
    if not m or not int(m[1], 16) & 1:
        print("no loop detection in this image: its probes are left out")
        return
    b.fw.config("mirror 3 2r", "vlan 10 1 2", "pvid 2 10")

    def probe():
        """A loop probe, as another switch's, with this test's number in its padding"""
        return [("B", b"\xff" * 6 + b"\x00\xe0\x4c\0\0\0" + b"\x88\x99\x23" + b"\x01\x02\x03\x04\x05\x06" + bytes(9) + b.frame("B", "all")[14:24] + bytes(20))]
    got = where(b.until(lambda got: where(got[0]) == "A,M", probe)[0])
    check(got == "A,M", f"loop detection on: another switch's loop probe, in on B's port in a VLAN that M isn't in: to A, and copied {got}")
    b.fw.config("loop off", "pvid 2 1", "vlan 10 d")


def after_a_restart(b):
    b.fw.config("mirror 3 2", "vlan 10 1t 2t")

    def there(want):
        b.hello()
        return [where(g) for g in b.until(lambda got: [where(g) for g in got] == want, lambda: [("A", b.frame("A", "B", t)) for t in (b"", tag(10))])]
    got = [there(["B,M", "B:10,M:10"])]
    c = b.net.labs["s"].console
    c.send("do sys.reset" if b.fw.om else "reset")
    c.expect(re.compile(rb"Setting MAC to: .*" + PROMPT.pattern, re.S), 60)		# the boot's prompt
    fw = fwcli.FwCli(fwcli.console_sender(c, 3), om=b.fw.om)

    def takes_it():
        """The older firmware loses what is typed at its first prompt, or while it says which links are up"""
        try:
            return fw.config(f"ip {SW_IP}")
        except (fwcli.NoAnswer, fwcli.Refused):
            return False
    until(takes_it)
    b.in_force()
    got.append(there(["B", "-"]))
    check(got == [["B,M", "B:10,M:10"], ["B", "-"]], f"a mirror of port 2 and a VLAN, not saved: a frame for B, and one in the VLAN, before a restart and after it {got}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("mirror: no passwordless sudo, skipped")
        return 0
    b = Bench(a)
    try:
        b.start()
        MAC["switch"] = bytes.fromhex(re.search(r"lladdr ([0-9a-f:]+)", b.net.sh("A", "ip", "neigh", "show", SW_IP).stdout)[1].replace(":", ""))
        as_the_chip(b, SETUPS, CHIP)
        as_the_chip(b, TAGGED_SETUPS, TAGGED, 10)
        whole_frames(b)
        two_copied_ports(b)
        a_lag_and_the_mirror(b)
        what_there_is_no_copy_of(b)
        conversations(b)
        loop_probes(b)
        as_the_chip(b, [("the mirror off again", ["mirror off"], {})], CHIP)
        after_a_restart(b)
    finally:
        b.stop()
    print("test_mirror: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""test_one_step.py - a setting loses no frame that it doesn't concern.

    net/test_one_step.py IMAGE [--rtlsim build/rtlsim]

Three Linux hosts on front ports 1-3 of a switch on OVS (tools/rtlswitch.py),
configured only through the firmware's CLI (lib/fwcli.py). Host 3 sends a frame
each millisecond, by turns to all and to host 2 alone. Meanwhile the switch gets
one setting after another that says nothing about those, and each is taken back:
host 2 gets every frame, once and in order. On the chip, such a setting is a
register or an entry of a table, and changes at once.

For rtlsim it is a set of new rules for Open vSwitch. On a busy machine rtlsim
can be interrupted between any two of them, and then frames could meet a part of
the set. Here it always is: what it sends goes through this test, which pauses
after each message about the rules.

The same goes for a new connection, when Open vSwitch still has the rules. And if
it refuses new ones because of a single one of them, or gives up on them as the
rest doesn't come, it has the right ones in the end all the same.
Needs sudo; skipped without it.
"""
import argparse, os, re, socket, subprocess, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Lab
from console import PROMPT
import fwcli
from waits import becomes, settled, until

failures = 0
SW_IP, HOSTS = "192.168.2.2", {"1": "192.168.2.11/24", "2": "192.168.2.12/24", "3": "192.168.2.13/24"}
PAUSE = 0.003
STATES, PORT_1 = 0x5310, 2 * 4		# MSTP_STATES, and front port 1's two bits there: physical 4 on the SWTG024AS
LOOPS = "loop detection"		# not every image has it
SETTINGS = [("port 1's frames copied to port 4, too", "mirror 4 1", "mirror off"), ("port 2's copied to port 1", "mirror 1 2t", "mirror off"),
            ("port 1 off", "port 1 off", "port 1 on"), ("ports 1 and 4 a group", "lag 1 1 4", "lag 1 d"), ("a VLAN for ports 1 and 4", "vlan 10 1 4", "vlan 10 d"),
            ("port 1 isolated", "isolate 1 4", "isolate 1 off"), ("IGMP snooping", "igmp on", "igmp off"), (LOOPS, "loop on", "loop off"),
            ("a limit for port 1", "bw out 1 0100", "bw out 1 off"), ("one for port 2 that is never reached", "bw out 2 4000", "bw out 2 off"),
            ("one for port 3's broadcasts, never reached", "storm 3 bcast 9000 pps", "storm 3 bcast off")]
# as root, from one host's namespace to another's: a frame each millisecond, by turns to all and to that host alone. Each has a sender's IP of its
# own, so that Open vSwitch goes by its rules for each. With 50 on their way it sends slowly: a busy machine would lose some for want of room.
# A line in is answered with how many it has sent, and the numbers of those that have come since the last line
STREAM = """
import ctypes, select, socket, struct, sys, time
def wire(host, proto):
    with open("/run/netns/" + host) as ns:
        if ctypes.CDLL(None).setns(ns.fileno(), 0):
            sys.exit("not in the namespace " + host)
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(proto))
    s.bind(("eth0", proto))
    return s
out, into = wire(sys.argv[1], 0), wire(sys.argv[2], 0x0800)
sender, to = out.getsockname()[4], into.getsockname()[4]
n, last, came, due = 0, -1, [], 0
while True:
    ready = select.select([into, sys.stdin], [], [], max(0, due - time.monotonic()))[0]
    if into in ready:
        f, a = into.recvfrom(2048)
        if a[2] != socket.PACKET_OUTGOING and f[23] == 253:		# our protocol number, one for experiments
            last = int.from_bytes(f[34:38], "big")
            came.append(last)
    elif ready:
        if not sys.stdin.readline():
            break
        print(n, *came, flush=True)
        came = []
    else:
        ip = struct.pack("!BBHHHBBHII", 0x45, 0, 46, 0, 0, 64, 253, 0, 10 << 24 | n, 0xffffffff)
        out.send((to if n % 2 else b"\\xff" * 6) + sender + b"\\x08\\0" + ip + struct.pack("!I22x", n))
        n += 1
        due = time.monotonic() + (0.001 if n - last < 50 else 0.02)
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


class Line:
    """Open vSwitch's connection to rtlsim, one message at a time. spoil: called with each rule on its way, it returns what goes on instead"""

    def __init__(self, path, to):
        self.path, self.to, self.ends, self.spoil, self.complaint = path, to, (), None, threading.Event()
        s = socket.socket(socket.AF_UNIX)
        s.bind(path)
        s.listen()
        threading.Thread(target=self.serve, args=(s,), daemon=True).start()

    def serve(self, s):
        while True:
            ovs, sim = s.accept()[0], socket.socket(socket.AF_UNIX)
            sim.connect(self.to)
            self.ends = ovs, sim
            for ends in (ovs, sim), (sim, ovs):
                threading.Thread(target=self.carry, args=(*ends, ends[0] is sim), daemon=True).start()

    def carry(self, a, b, rules):
        try:
            with a.makefile("rb") as f:
                while len(head := f.read(8)) == 8:
                    kind, m = head[1], head + f.read(int.from_bytes(head[2:4], "big") - 8)
                    if rules and self.spoil and kind == 4 and m[12:16] == b"\0\0\x08\xfd":		# a bundle's message with a rule
                        m = self.spoil(m)
                    b.sendall(m)
                    if rules and kind in (4, 14, 29):		# EXPERIMENTER, a bundle's; FLOW_MOD, METER_MOD
                        time.sleep(PAUSE)
                    if not rules and kind == 1:		# ERROR
                        self.complaint.set()
        except OSError:
            pass
        self.cut(a, b)

    def cut(self, *ends):
        for s in ends or self.ends:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("one_step: no passwordless sudo, skipped")
        return 0
    lab = Lab(a.image, name=f"o{os.getpid() % 100000}", hosts=HOSTS, rtlsim=a.rtlsim, console=True, stderr=open(os.devnull, "w"))
    stream, heard = None, []

    def in_force(front="3"):
        """Open vSwitch has all the rules, and the switch knows this host"""
        settled(lab, lab.host_ns(front), SW_IP)

    def sent():
        """How many frames host 3 has sent. Host 2 has heard those that came"""
        print(file=stream.stdin, flush=True)
        n, *came = map(int, stream.stdout.readline().split())
        heard.extend(came)
        return n

    def wrong(*settings):
        """What is wrong with the frames of the time in which the switch gets these: '' if nothing is. Once host 2 has heard a later one, none of
        them comes any more"""
        first = sent()
        for s in settings:
            s() if callable(s) else fw.cmd(s)
            in_force()
        last = sent()
        until(lambda: sent() and heard and heard[-1] >= last)
        want, got = range(first, last), [n for n in heard if first <= n < last]
        heard[:] = [n for n in heard if n >= last]
        lost = set(want) - set(got)
        return f"{len(lost)} of {len(want)} lost, {sum(n % 2 for n in lost)} of them for host 2 alone" if lost else \
            "" if got == list(want) else "some twice, or not in order"

    def spanning_tree(state):
        states = int(re.search(r"VAL: 0x([0-9a-f]{8})", fw.cmd(f"regget {STATES:x}"))[1], 16)
        return f"regset {STATES:x} {states & ~(3 << PORT_1) | state << PORT_1:08x}"

    def rules():
        """What Open vSwitch has, but for its counts and times"""
        return sorted(re.sub(r"(cookie|duration|n_packets|n_bytes|idle_age|hard_age)=\S+ ", "", r) for r in lab.ovs.ofctl("dump-flows", lab.name).splitlines()[1:])

    def refused(m):
        """The first rule that comes new names a meter that isn't there: one instruction more in its FLOW_MOD"""
        if m[32 + 17] != 0:		# not an add
            return m
        line.spoil = None
        at = 72 + (int.from_bytes(m[74:76], "big") + 7) // 8 * 8		# behind the match
        rule = m[28:at] + bytes((0, 6, 0, 8, 0, 0, 0, 77)) + m[at:]
        return m[:2] + (28 + len(rule)).to_bytes(2, "big") + m[4:26] + (4 + len(rule)).to_bytes(2, "big") + rule

    def late(m):
        """The first rule comes once Open vSwitch says that it has given up on them"""
        line.spoil = None
        line.complaint.clear()
        line.complaint.wait(60)
        return m

    try:
        lab.start(attach=False)
        check(lab.console.expect(PROMPT, 60), "boots to the prompt")
        fw = fwcli.FwCli(fwcli.console_sender(lab.console))
        fw.config(f"ip {SW_IP}")
        settings = [s for s in SETTINGS if s[0] != LOOPS or fw.takes(s[1], s[2])]
        if settings != SETTINGS:
            print(f"no {LOOPS} in this image: it is left out")
        line = Line(os.path.join(lab.dir, "slow.sock"), lab.sock)
        lab.sock = line.path
        lab.attach()
        for f in HOSTS:
            in_force(f)
        with open(os.path.join(lab.dir, "vswitchd.pid")) as f:
            lab.ovs.run("ovs-appctl", "-t", os.path.join(lab.dir, f"ovs-vswitchd.{f.read().strip()}.ctl"), "upcall/disable-megaflows")
        stream = subprocess.Popen(["sudo", "-n", sys.executable, "-c", STREAM, lab.host_ns("3"), lab.host_ns("2")], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True)
        got = wrong(in_force)
        check(not got, f"host 2 gets all of host 3's frames {got}")

        opened, closed, is_open = spanning_tree(3), spanning_tree(1), rules()
        got = [wrong(closed)]
        is_closed = rules()
        got.append(wrong(opened))
        check(got == ["", ""] and is_closed != is_open == rules(), f"spanning tree closes port 1, and opens it: all of them {got}")
        got = {}
        for name, there, back in settings:
            got[name] = [wrong(there), rules() != is_open, wrong(back, lambda: in_force("1")), rules() == is_open]
        got = {name: g for name, g in got.items() if g != ["", True, "", True]}
        check(not got, f"{len(settings)} other settings, there and back: each changes the rules, and all of them {got or ''}")
        got = wrong(line.cut)
        check(not got and rules() == is_open, f"Open vSwitch connects anew, and still has the rules: all of them {got}")

        for how, what, timeout in (refused, "refuses new rules, as one of them names a meter that isn't there", 10), \
                (late, "gives up on new rules, as the first comes a second too late", 1):
            lab.ovs.vsctl("set", "open", ".", f"other_config:bundle-idle-timeout={timeout}")		# in seconds; 10 is what it has by itself
            line.spoil = how
            fw.cmd(closed)
            right = becomes(rules, is_closed) == is_closed and not line.spoil
            in_force()
            lab.ovs.vsctl("set", "open", ".", "other_config:bundle-idle-timeout=10")
            fw.cmd(opened)
            in_force()
            got = wrong(line.cut, closed, opened)
            check(right and not got, f"it {what}: in the end it has the right ones, and all frames pass again after a new connection {right, got}")
    finally:
        if stream:
            stream.stdin.close()	# its loop ends
        lab.stop()
    print("test_one_step: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

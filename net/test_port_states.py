#!/usr/bin/env python3
"""test_port_states.py - what a port passes and learns in each of spanning tree's states.

    net/test_port_states.py IMAGE [--rtlsim build/rtlsim]

Linux hosts on front ports 1-3 of a switch on OVS (tools/rtlswitch.py),
configured only through the firmware's CLI (lib/fwcli.py).

With spanning tree off, the firmware leaves the ports' states alone, and the
test sets port 2's with the CLI's regset:
- disabled, blocking and learning: nobody gets what host 2 sends, and host 2
  gets nothing; forwarding: both;
- the firmware's l2 has who sent it, on port 2, if the port was learning or
  forwarding, and not in the other two states;
- what is for an address that was learned there goes to nobody while the port
  is learning, and to host 2 alone once it is forwarding;
- host 1's address comes in on the learning port, as through a loop: it is known
  there from then on, and host 3 doesn't reach host 1 until that sends again;
- with `igmp on`, host 2's IGMP report reaches the firmware in each state: it
  puts the port into the report's group.
An RTL8372 gave the first two answers and the last when it was asked in the same
way, and it lost what was for a host whose broadcasts a loop had brought to a
learning port.

Then the firmware's spanning tree opens the port: it blocks for 4 seconds and
learns for 4, the shortest there is, or longer if the machine is too busy for
that. Who sent something in the first isn't known, and what is for him goes to
all; who did in the second is, and what is for him goes to host 2 alone from
the first frame on. A report reaches the firmware from there as before, and now
it has to drop it: RTLPlayground's does since 2026-11-09, and one from before
puts a port into a group that spanning tree has closed.

That nobody gets a frame is certain once later ones have come, and so is that
the switch doesn't know a sender, once it knows a later one, or that the firmware
drops a report, once it has taken a later one.
Needs sudo; skipped without it.
"""
import argparse, itertools, os, re, struct, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Lab
from hwprobe import Switch
from console import PROMPT
import fwcli, waits
from waits import settled, until

failures = 0
SW_IP, HOSTS = "192.168.2.2", {"1": "192.168.2.11/24", "2": "192.168.2.12/24", "3": "192.168.2.13/24"}
PHYS = {"1": 4, "2": 5}		# front port: physical, on the SWTG024AS
SHIFT = 2 * PHYS["2"]		# front port 2's two bits in MSTP_STATES
STATES = "disabled", "blocking", "learning", "forwarding"
DISABLED, BLOCKING, LEARNING, FORWARDING = range(4)
ALL = "ff" * 6
# in a host's namespace: a line in is a frame to send, or an empty one; the lines out are the numbers of those that came by then,
# and an empty one
WIRE = """
import socket, sys
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x88b5))
s.bind(("eth0", 0x88b5))
print("ready", flush=True)
for line in sys.stdin:
    if line != "\\n":
        s.send(bytes.fromhex(line))
    try:
        while True:
            f, a = s.recvfrom(2048, socket.MSG_DONTWAIT)
            if a[2] != socket.PACKET_OUTGOING:
                print(f[14:18].hex())
    except BlockingIOError:
        print(flush=True)
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def csum(b):
    s = sum(struct.unpack(f"!{len(b) // 2}H", b))
    return struct.pack("!H", ~(s % 0xffff) & 0xffff)


class Groups(Switch):
    """The groups in the chip's table, read with the firmware's regget and regset"""
    def __init__(self, typed):
        super().__init__("rtlsim")
        self.cmd = lambda *lines: "".join(map(typed, lines))

    def ports(self, group):
        """Those that are in this one, physical"""
        found, _, _, b, c = self.l3mc_lookup(group)
        return {p for p in range(10) if ((c & 0xff) << 2 | b >> 30) >> p & 1} if found else set()


class Host:
    numbers = itertools.count(1)

    def __init__(self, lab, front):
        self.p = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", lab.host_ns(front), sys.executable, "-c", WIRE],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.p.stdout.readline()
        self.numbers_heard = []

    def heard(self, frame=""):
        """The numbers of all frames that have come so far. It sends that one before, if there is any"""
        print(frame, file=self.p.stdin, flush=True)
        while (line := self.p.stdout.readline()) > "\n":
            self.numbers_heard.append(line.strip())
        return self.numbers_heard

    def send(self, mac, to=ALL):
        """A frame from that address. Returns its number."""
        n = f"{next(self.numbers):08x}"
        self.heard((to + mac + "88b5" + n).ljust(120, "0"))
        return n

    def joins(self, mac, group):
        """An IGMP report, version 2, from that address"""
        to = bytes(int(x) for x in group.split("."))
        head, tail = struct.pack("!BBHIBB", 0x45, 0, 28, 0, 1, 2), bytes((192, 168, 2, 12)) + to
        says = b"\x16\0" + csum(b"\x16\0" + to) + to
        self.heard("01005e" + bytes((to[1] & 0x7f, *to[2:])).hex() + mac + "0800" + (head + csum(head + tail) + tail + says).hex().ljust(92, "0"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("port_states: no passwordless sudo, skipped")
        return 0
    lab = Lab(a.image, name=f"g{os.getpid() % 100000}", hosts=HOSTS, rtlsim=a.rtlsim, console=True, stderr=open(os.devnull, "w"))
    hosts, macs, free = {}, (f"02eeee0000{n:02x}" for n in itertools.count(1)), (f"239.1.1.{n}" for n in itertools.count(1))

    def typed(line):
        """The answer to a command that the firmware has got whole, as its echo shows: one from before the object model loses
        some of what is typed while it is busy"""
        for _ in range(20):
            if line in (answer := fw.cmd(line)):
                return answer
        raise SystemExit(f"port_states: {line!r} doesn't get through")

    def register():
        """All ports' states"""
        return int(re.search(r"VAL: 0x([0-9a-f]{8})", typed("regget 5310"))[1], 16)

    def state():
        return register() >> SHIFT & 3

    def set_state(s):
        typed(f"regset 5310 {register() & ~(3 << SHIFT) | s << SHIFT:08x}")
        return comes(s)

    def in_force():
        """Open vSwitch has all the rules. Host 3 asks, whose port is always open"""
        settled(lab, lab.host_ns("3"), SW_IP)

    def comes(s):
        """Whether the port gets into that state, not past it, and Open vSwitch does what it means"""
        until(lambda: state() >= s, 180)
        in_force()
        return state() == s

    def through():
        """All that was sent before is where it goes, and the switch knows who sent it: so it is with a frame from an address of its
        own, and then with another"""
        for _ in range(2):
            mac = next(macs)
            n = hosts["1"].send(mac)
            until(lambda: n in hosts["3"].heard() and port_of(mac) == "1")

    def who_gets(n):
        """The hosts that get this frame: each as often as it does"""
        through()
        return [h for h in HOSTS for x in hosts[h].heard() if x == n]

    def port_of(mac):
        """Where the firmware's l2 has it, or None"""
        l2 = {p.lower(): v for p, v in fw.read("l2").items()}
        m = re.search(r"\bport (\d+)", l2.get(f"state.l2.{':'.join(re.findall('..', mac))}/1", ""))
        return m and m[1]

    def known(mac, port="2"):
        """The switch knows it on this port, and Open vSwitch has the rule for it"""
        ok = until(lambda: port_of(mac) == port)
        in_force()
        return ok

    def taken(front):
        """A host there joins a group that nobody has been in, and the firmware puts the port into it"""
        group = next(free)
        hosts[front].joins(next(macs), group)
        return until(lambda: PHYS[front] in groups.ports(group))

    def opens(delay):
        """Spanning tree opens port 2, with so many seconds in each state on the way, and host 2 sends something in each: {state:
        from which address}, and {state: whether the firmware takes host 2's report}. None if the port wasn't in it any more when
        the frame was through"""
        fw.config("stp off")
        set_state(DISABLED)
        fw.config("stp maxage 6", f"stp fwd {delay}", "stp port 2 edge off", "stp on")
        senders, joined = {}, {}
        for s in BLOCKING, LEARNING:
            in_time = comes(s)
            hosts["2"].send(senders.setdefault(STATES[s], next(macs)))
            through()
            group = next(free)
            hosts["2"].joins(next(macs), group)
            in_time &= taken("1")		# a later one
            joined[STATES[s]] = PHYS["2"] in groups.ports(group)
            if not in_time or state() != s:
                return None
        return (senders, joined) if comes(FORWARDING) else None

    try:
        lab.start(attach=False)
        check(lab.console.expect(PROMPT, 60), "boots to the prompt")
        fw = fwcli.FwCli(fwcli.console_sender(lab.console))
        groups = Groups(typed)
        fw.config(f"ip {SW_IP}")
        fw.config("igmp on")
        lab.attach()
        for f in HOSTS:		# from now on it has a link
            settled(lab, lab.host_ns(f), SW_IP)
            hosts[f] = Host(lab, f)

        learned = next(macs)
        for s, name in enumerate(STATES):
            if not set_state(s):
                check(False, f"{name}: port 2 is in that state")
                continue
            if s == FORWARDING:
                got = who_gets(hosts["1"].send(next(macs), learned))
                check(got == ["2"], f"{name}: what is for the one that was learned before goes to host 2 alone, though he has sent nothing since {got}")
            mac, both = next(macs), s == FORWARDING
            got = who_gets(hosts["2"].send(mac)), who_gets(hosts["1"].send(next(macs)))
            check(got == ((["1", "3"], ["2", "3"]) if both else ([], ["3"])),
                  f"{name}: a broadcast of host 2's goes to {'hosts 1 and 3' if both else 'nobody'}, and one of host 1's to {'hosts 2 and 3' if both else 'host 3 alone'} {got}")
            got = known(mac) if s >= LEARNING else port_of(mac) is not None
            check(got == (s >= LEARNING), f"{name}: the switch {'knows' if s >= LEARNING else 'does not know'} who sent it{', on port 2' if s >= LEARNING else ''}")
            check(taken("2"), f"{name}: the firmware gets host 2's IGMP report, and puts port 2 into its group")
            if s == LEARNING:
                learned = mac
                got = who_gets(hosts["1"].send(next(macs), learned))
                check(got == [], f"{name}: what host 1 has for him goes to nobody {got}")

        mac = next(macs)
        set_state(LEARNING)
        hosts["1"].send(mac)
        at_1 = known(mac, "1"), who_gets(hosts["3"].send(next(macs), mac))
        hosts["2"].send(mac)
        at_2 = known(mac), who_gets(hosts["3"].send(next(macs), mac))
        hosts["1"].send(mac)
        again = known(mac, "1"), who_gets(hosts["3"].send(next(macs), mac))
        check((at_1, at_2, again) == ((True, ["1"]), (True, []), (True, ["1"])),
              f"host 1's address comes in on the learning port 2: it is known there, and host 3's frame doesn't reach host 1 until that sends again {at_1, at_2, again}")

        for delay in 4, 8, 15, 30, 30, 30:		# a machine that is too busy lets the time for a state go by
            if (opened := opens(delay)) or waits.given_up:
                break
        check(opened, "spanning tree on: port 2 is blocking, then learning, then forwarding, and host 2 sends something in the first two")
        senders, joined = opened or ({}, None)
        check(joined == {"blocking": False, "learning": False}, f"the firmware drops host 2's IGMP reports while it keeps the port closed {joined}")
        got = {s: (port_of(mac), who_gets(hosts["1"].send(next(macs), mac))) for s, mac in senders.items()}
        check(got == {"blocking": (None, ["2", "3"]), "learning": ("2", ["2"])},
              f"open now, the switch knows who sent something while it was learning, and what is for him goes to host 2 alone; "
              f"what is for the one from before that goes to all {got}")
    finally:
        for h in hosts.values():
            h.p.stdin.close()	# its loop ends
        lab.stop()
    print("test_port_states: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

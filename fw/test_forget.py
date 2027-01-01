#!/usr/bin/env python3
"""test_forget.py - the switch forgets the addresses that it has to, also on a chip that now and then takes others, in rtlsim --control.

    fw/test_forget.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The firmware has the chip forget what it learned at some ports by one register:
a bit for each port, and one that says "do it". When all of them come in one
write, an RTL8372 now and then takes the ports that the register had before.
Those that were meant keep their addresses, and what is for a computer that has
moved goes to its old place. rtlsim --stale-flush N has every Nth time go wrong
so. There it has to be right each time all the same.

Three switches are at the first three copper ports, the root at the first one,
with computers behind the other two. On a chip that does as it is told, on one
that goes wrong every second time, and on one that always does:
- the root tells of a change in the network, three times: the addresses at the
  other two ports go, as some of those computers may be elsewhere now;
- the second switch has found a shorter way to the root. So that port is shut,
  its addresses go, and the third port's stay;
- l2 forget: the third port's go, too.
"""
import argparse, json, os, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../oldnew"))
from bench import Bench, PROMPT
import fwcli

SECOND = 1_000_000		# in firmware time
STATES, FORWARDING = "5310", 3			# the register with the ports' spanning tree states, 2 bits each
ROOT = "100002eeeeee0001"		# a bridge: its priority and its address
# A BPDU's flags: what the sender's port is, which passes frames, and what else
DESIGNATED, TO_THE_ROOT, CHANGE, PROPOSAL, AGREEMENT = 0x3c, 0x38, 0x01, 0x02, 0x40
EACH = 5				# computers behind a switch
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


class Switch:
    """At a port. The root, or one nearer to it than ours, says every 2 seconds how far it is from there; another one
    agrees when ours asks whether its port may open"""
    def __init__(self, b, port, bridge, cost=None):
        self.b, self.port, self.bridge, self.cost, self.next = b, port, bridge, cost, 0
        b.devices.append(self)

    def says(self, flags, cost):
        p = bytes.fromhex(f"42420300000202{flags:02x}{ROOT}{cost:08x}{self.bridge}" "8001" "0000" "1400" "0200" "0f00" "00")
        self.b.sim.nic_inject(self.port, (bytes.fromhex("0180c2000000" + self.bridge[4:]) + len(p).to_bytes(2, "big") + p).ljust(60, b"\0"))

    def take(self, port, frame):
        if port == self.port and self.cost is None and frame[:6] == bytes.fromhex("0180c2000000") and frame[21] & PROPOSAL:
            self.says(TO_THE_ROOT | AGREEMENT, 40000)

    def tick(self, now):
        if self.cost is not None and now >= self.next:
            self.says(DESIGNATED, self.cost)
            self.next = now + 2 * SECOND


def on(a, every):
    """All of it, on a chip that goes wrong every so many times, or never"""
    chip = {None: "a chip that does as it is told", 2: "one that goes wrong every second time", 1: "one that always goes wrong"}[every]
    ports = json.load(open(a.board or os.path.join(paths.OVS, "boards/swgt024_v2_0_unmanaged.json")))["ports"]	# rtlsim's default
    one, two, three = (p["phys"] for p in [p for p in ports if "sfp" not in p][:3])
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim, args=["--stale-flush", str(every)] if every else [])

    def open_(port):
        v = next((int(l.split()[2], 16) for l in b.reg_dump() if l.startswith(f"r {STATES} ")), 0)
        return v >> 2 * port & 3 == FORWARDING

    def talk(*at):
        for port in at:
            for h in range(EACH):
                b.sim.nic_inject(port, b"\xff" * 6 + bytes((2, 0, 0, 12, port, h)) + b"\x88\xb5" + bytes(46))
        b.advance(b.now + SECOND // 20)

    def known():
        """How many of the computers behind each of the two switches the chip knows"""
        macs = [(int(w[2], 16) & 0xffff) << 32 | int(w[1], 16) for w in (l.split() for l in b.table("l2"))]
        return tuple(sum(m >> 8 == 0x0200000c << 8 | port for m in macs) for port in (two, three))
    try:
        b.wait_uart(PROMPT, 30 * SECOND)
        b.advance(b.now + 10_000)
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 3 * SECOND)[1], a.board)
        fw.config("stp on")
        root, second, _ = Switch(b, one, ROOT, 0), Switch(b, two, "200002eeeeee0002"), Switch(b, three, "300002eeeeee0003")
        for port in one, two, three:
            b.link(port, True, "1g")
        end = b.now + 60 * SECOND
        while not all(map(open_, (one, two, three))) and b.now < end:
            b.advance(b.now + SECOND // 10)
        talk(two, three)
        if known() != (EACH, EACH):
            check(False, f"{chip}: the three ports are open, and the computers known {known()}")
            return
        left = []
        for _ in range(3):
            talk(two, three)
            root.says(DESIGNATED | CHANGE, 0)
            b.advance(b.now + SECOND)
            left.append(known())
        check(left == [(0, 0)] * 3, f"{chip}: the root tells of a change, three times. Known after each, of {EACH} and {EACH}: {left}")
        talk(two, three)
        second.cost = 10
        b.advance(b.now + SECOND)
        check(known() == (0, EACH) and not open_(two), f"{chip}: the second port is shut. Known after it, of {EACH} there and {EACH} at the third: {known()}")
        talk(three)
        fw.config("l2 forget")
        check(known() == (0, 0), f"{chip}: l2 forget. Known after it: {known()}")
    finally:
        b.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    on(a, None)
    if "--stale-flush" in subprocess.run([a.rtlsim, "--help"], stdin=subprocess.DEVNULL, capture_output=True, text=True).stderr:
        on(a, 2)
        on(a, 1)
    else:
        print("skipped: a chip that goes wrong (this rtlsim has no --stale-flush)")
    print("test_forget: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

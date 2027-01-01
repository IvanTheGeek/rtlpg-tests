#!/usr/bin/env python3
"""test_stp_link.py - spanning tree sees a changed link at once, in rtlsim --control.

    fw/test_stp_link.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The chip tells the firmware of a changed link, by an interrupt. The first two
copper ports lead to the root. The first one is the way there, and the second
one, which is longer, is shut. A computer is at the third one, which is open.
- The first cable is pulled, at ten moments a tenth of a second apart. The
  second port is open within a twentieth of a second. A firmware that looks at
  its links once a second takes up to a second, and for so long a ring that
  loses a cable is cut in two.
- The same when the third cable goes at the same moment.
- The computer's cable is out for a twentieth of a second, at ten such moments.
  It may lead to another switch by then, so the port starts anew, shut. Such a
  firmware doesn't notice, and the port stays open.
"""
import argparse, json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../oldnew"))
from bench import Bench, PROMPT
import fwcli

failures = 0
ROOT, OTHER = "100002eeeeee0001", "200002eeeeee0002"		# the bridges, each a priority and an address
SECOND = 1_000_000		# in firmware time
SOON = SECOND // 20
STATES, FORWARDING = "5310", 3			# the register with the ports' spanning tree states, 2 bits each
TIMES = 10


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


class Bridge:
    """At a port: says every 2 seconds, and once it gets its cable, how far it is from the root"""
    def __init__(self, b, port, bridge, cost):
        self.b, self.port, self.next = b, port, 0
        p = bytes.fromhex(f"42420300000202" f"3c{ROOT}{cost:08x}{bridge}" "8001" "0000" "1400" "0200" "0f00" "00")
        self.says = (bytes.fromhex("0180c2000000" + bridge[4:]) + len(p).to_bytes(2, "big") + p).ljust(60, b"\0")
        b.devices.append(self)

    def take(self, port, frame):
        pass

    def tick(self, now):
        if now >= self.next:
            self.b.sim.nic_inject(self.port, self.says)
            self.next = now + 2 * SECOND


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    ports = json.load(open(a.board or os.path.join(paths.OVS, "boards/swgt024_v2_0_unmanaged.json")))["ports"]	# rtlsim's default
    one, two, three = (p["phys"] for p in [p for p in ports if "sfp" not in p][:3])
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim)

    def open_(port):
        v = next((int(l.split()[2], 16) for l in b.reg_dump() if l.startswith(f"r {STATES} ")), 0)
        return v >> 2 * port & 3 == FORWARDING

    def after(cond, most, step):
        """How long until then, in firmware time, or None"""
        begun = b.now
        while not cond():
            if b.now - begun >= most:
                return None
            b.advance(b.now + step)
        return b.now - begun

    def cable(port, up):
        b.link(port, up, "1g")
        if up and port == one:
            root.next = 0

    def ms(times):
        return ", ".join("never" if t is None else f"{t / 1000:.0f}" for t in times)

    try:
        b.wait_uart(PROMPT, 30 * SECOND)
        b.advance(b.now + 10_000)
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 3 * SECOND)[1], a.board)
        fw.config("stp on")
        root, _ = Bridge(b, one, ROOT, 0), Bridge(b, two, OTHER, 10)
        for port in one, two, three:
            cable(port, True)

        def rests():
            return open_(one) and not open_(two) and open_(three)
        if after(rests, 60 * SECOND, SECOND // 10) is None:
            check(False, "the way to the root is open, the longer one is shut, and the computer's port is open")
            return 1

        def again():
            """The cables are in, and all is as it was"""
            for port in one, three:
                cable(port, True)
            b.advance(b.now + SECOND // 2)
            if after(rests, 60 * SECOND, SECOND // 10) is None:
                raise RuntimeError("the ports don't come to rest")

        def pulled(which, at):
            b.advance(b.now + at)
            for port in which:
                cable(port, False)
            took = after(lambda: open_(two), 20 * SECOND, SECOND // 200)
            again()
            return took

        def moved(at):
            """Whether the computer's port is still open when its cable is back"""
            b.advance(b.now + at)
            cable(three, False)
            b.advance(b.now + SOON)
            cable(three, True)
            b.advance(b.now + SOON)
            still = open_(three)
            again()
            return still
        moments = [n * SECOND // 10 for n in range(TIMES)]
        for which, what in ((one,), "the cable to the root is pulled"), ((one, three), "and another one in the same moment"):
            took = [pulled(which, at) for at in moments]
            check(None not in took and max(took) <= SOON, f"{what}, {TIMES} times: the longer way is open after {ms(took)} ms")
        still = [moved(at) for at in moments]
        check(not any(still), f"a cable is out for {SOON // 1000} ms, {TIMES} times: the port stayed open in {sum(still)}")
    finally:
        b.close()
    print("test_stp_link: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

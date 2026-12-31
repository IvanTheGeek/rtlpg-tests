#!/usr/bin/env python3
"""test_ring_ovs.py - a ring loses its root, and all but one or two of its switches are bridges of Open vSwitch.

    net/test_ring_ovs.py IMAGE [--two] [--rtlsim build/rtlsim]

The ring of net/ring.py, and switch d, the root, on a cable to a, as in net/test_ring_root.py. Only b is a simulated switch, with
--two b and c. The others are bridges of Open vSwitch with its own rapid spanning tree, as switches of another maker would be. Three
times the cable to d is pulled, and plugged in again once all is quiet.
- There is no loop, which would bring each broadcast of a host back to it.
- No host does without another one's broadcasts for more than 5 seconds.
- Then each broadcast gets to each other host once.
The news that the root is gone goes round the ring, and so does old news that it is there. Such a bridge now and then passes old news
on, and agrees to worse news while its other port is open. So the firmware has to know old news from new. RTLPlayground's of
2026-12-29 has a loop of 6 to 12 seconds in place b, nearly each time. In b and c it has none, since a port that was the way to the
root a moment ago stays shut for 15 seconds there. One that opens it sooner and does nothing else has a loop in half of the tries.
Needs sudo; skipped without it.
"""
import argparse, os, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
from ring import FEW, IP, Ring
from waits import until

failures = 0
PRIO = {"a": 2, "b": 4, "c": 8, "d": 1}
TIMES = 3
LONGEST = 5					# seconds without another host's broadcasts
CHANGE = 0x01					# in a BPDU's flags


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--two", action="store_true", help="two simulated switches in the ring, not one")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("ring_ovs: no passwordless sudo, skipped")
        return 0
    ours = "bc" if a.two else "b"
    ring = Ring(a.image, a.rtlsim, [("a.2", "d.2")], {sw: prio for sw, prio in PRIO.items() if sw not in ours})

    def settings():
        for sw in ours:
            ring.fw[sw].config(f"ip {IP[sw]}", f"stp prio {PRIO[sw]}", "stp on")

    def quiet(root):
        """Whether each cable's last four BPDUs name that root and speak of no change: they are 2 seconds apart, and what a switch heard
        before counts for 6"""
        said = PRIO[root] << 60 | int(ring.mac[root].replace(":", ""), 16)
        return all([(r, f & CHANGE) for _, f, r, _ in e.heard[-4:]] == [(said, 0)] * 4 for e in ring.ears.values())

    def comes_to_rest(what, root, begun):
        t = time.monotonic()
        rest = until(lambda: quiet(root))
        check(rest, f"{what}: {root} is the root, " + (f"and all is quiet after {time.monotonic() - t:.1f} s" if rest else "but it doesn't come to rest"))
        if begun:
            (still, text), (seconds, who) = ring.no_loop(begun, FEW), ring.longest(begun)
            check(still, "  " + text)
            check(seconds <= LONGEST, f"  nobody does without for long: {who} for {seconds:.1f} s")
        odd = ring.odd()
        check(not odd, f"  each broadcast gets to each other host once from then on {odd or ''}")
        return rest

    try:
        ring.start(settings)
        if comes_to_rest(f"the ring with {' and '.join(ours)} simulated and Open vSwitch's bridges in the other places", "d", None):
            for no in range(1, TIMES + 1):
                begun = ring.now()
                ring.net.link("d.2", False)
                comes_to_rest(f"the cable to d is pulled, {no} of {TIMES}", "a", begun)
                begun = ring.now()
                ring.net.link("d.2", True)
                comes_to_rest("it is back", "d", begun)
    finally:
        ring.stop()
    print("test_ring_ovs: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""test_ring_ovs.py - a ring loses its root, and all but one or two of its switches are bridges of Open vSwitch.

    net/test_ring_ovs.py IMAGE [--two | --priority] [--rtlsim build/rtlsim]

The ring of net/ring.py, and switch d, the root, on a cable to a, as in net/test_ring_root.py. Only b is a simulated switch, with
--two b and c. The others are bridges of Open vSwitch with its own rapid spanning tree, as switches of another maker would be. Three
times the cable to d is pulled, and plugged in again once all is quiet. With --priority there is no d, and a is the root. Three times it
gets a worse priority than b's, and then its old one back.
- There is no loop, which would bring each broadcast of a host back to it.
- No host does without another one's broadcasts for more than 5 seconds.
- Then each broadcast gets to each other host once.
The news that the root is gone goes round the ring, and so does old news that it is there. Such a bridge now and then passes old news
on, and agrees to worse news while its other port is open. So the firmware has to know old news from new. RTLPlayground's of
2026-12-29 has a loop of 7 to 18 seconds in place b, nearly each time. In b and c it has none, since a port that was the way to the
root a moment ago stays shut for 15 seconds there. One that opens it sooner and does nothing else has a loop in half of the tries.
When a gets a worse priority, c goes on about the old one, and b hears from a itself that it has another. A firmware that doesn't put
that together has a loop of a second in most of the tries. RTLPlayground's tells of a change with the next regular BPDU only. Here, where a
change comes right after one, it has no loop, but a host does without for 4 to 5 seconds, and with its object-model version for up to 11.
If Open vSwitch has the fixes of github.com/IvanTheGeek/ovs (main-itg), all three have a loop of 7 to 15 seconds each time.
Needs sudo; skipped without it.
"""
import argparse, os, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
from ring import IP, Ring
from waits import until

failures = 0
PRIO = {"a": 2, "b": 4, "c": 8, "d": 1}
WORSE = 12					# a's other priority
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
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--two", action="store_true", help="two simulated switches in the ring, not one")
    how.add_argument("--priority", action="store_true", help="the root doesn't go, but gets a worse priority")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("ring_ovs: no passwordless sudo, skipped")
        return 0
    ours, prio = "bc" if a.two else "b", dict(PRIO)
    if a.priority:
        del prio["d"]
    ring = Ring(a.image, a.rtlsim, [] if a.priority else [("a.2", "d.2")], {sw: p for sw, p in prio.items() if sw not in ours})

    def settings():
        for sw in ours:
            ring.fw[sw].config(f"ip {IP[sw]}", f"stp prio {PRIO[sw]}", "stp on")

    def quiet(root):
        """Whether each cable's last four BPDUs name that root and speak of no change: they are 2 seconds apart, and what a switch heard
        before counts for 6"""
        said = prio[root] << 60 | int(ring.mac[root].replace(":", ""), 16)
        return all([(r, f & CHANGE) for _, f, r, _ in e.heard[-4:]] == [(said, 0)] * 4 for e in ring.ears.values())

    def comes_to_rest(what, root, begun):
        t = time.monotonic()
        rest = until(lambda: quiet(root))
        check(rest, f"{what}: {root} is the root, " + (f"and all is quiet after {time.monotonic() - t:.1f} s" if rest else "but it doesn't come to rest"))
        if begun:
            (still, text), (seconds, who) = ring.no_loop(begun), ring.longest(begun)
            check(still, "  " + text)
            check(seconds <= LONGEST, f"  nobody does without for long: {who} for {seconds:.1f} s")
        odd = ring.odd()
        check(not odd, f"  each broadcast gets to each other host once from then on {odd or ''}")
        return rest

    def priority(p):
        prio["a"] = p
        ring.priority("a", p)

    try:
        ring.start(settings)
        if a.priority:
            steps = [("a gets a worse priority", "b", lambda: priority(WORSE)), ("it has its old one back", "a", lambda: priority(PRIO["a"]))]
        else:
            steps = [("the cable to d is pulled", "a", lambda: ring.net.link("d.2", False)), ("it is back", "d", lambda: ring.net.link("d.2", True))]
        if comes_to_rest(f"the ring with {' and '.join(ours)} simulated and Open vSwitch's bridges in the other places", steps[1][1], None):
            for no in range(1, TIMES + 1):
                for what, root, change in steps:
                    begun = ring.now()
                    change()
                    comes_to_rest(f"{what}, {no} of {TIMES}", root, begun)
    finally:
        ring.stop()
    print("test_ring_ovs: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

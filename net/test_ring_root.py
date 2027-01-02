#!/usr/bin/env python3
"""test_ring_root.py - a ring of three switches loses its root, and spanning tree is on.

    net/test_ring_root.py IMAGE [--rtlsim build/rtlsim]

The ring of net/ring.py: switches a, b and c, a cable between each two of them, and a host on each one. A fourth switch, d,
hangs on a by one cable and is the root, and a is the next best one. Then
- d is switched off, so a is the root;
- c gets a better priority than a, so c is the root;
- c gets its old priority back, so a is again.
The news of a root that is gone goes around the ring, from each switch to the next one, until it is too old. A switch that takes
it in with its other port open closes the ring.
- There is no loop, which would bring each broadcast of a host back to it.
- No host does without another one's broadcasts for more than 5 seconds: a port that has to open does so once the other end has
  agreed. One that nobody agrees with waits for 15 or 30.
- Then the right end of the ring is shut, and each broadcast gets to each other host once.
What happens depends on the order in which the switches send, which stays as it was when spanning tree was turned on, and on when
the change comes. So spanning tree is turned off and on again at a, then at c, then at b, a third of two seconds apart, and each
change comes right after a BPDU on the cable between b and c. RTLPlayground's firmware of 2026-12-29 then has a loop of 2 to 7
seconds when d goes, one of 4 to 9 when c gets its old priority back, or both. If the second one stays out, a host can be cut
off for 10 to 16 seconds. With b before c there is none.
Needs sudo; skipped without it.
"""
import argparse, os, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
from ring import FORWARDING, IP, Ring
from waits import until

failures = 0
PRIO = {"a": 2, "b": 4, "c": 8, "d": 0}
SHUT = {"d": "c.2", "a": "c.2", "c": "b.1"}	# the end that is shut, for each root
STEPS = [("d, the root, is switched off", None, "a"), ("c gets a better priority than a", 1, "c"),
         ("c gets its old one back", 8, "a")]
HELLO = 2					# seconds: the firmware's own
LONGEST = 5					# seconds without another host's broadcasts
CHANGE = 0x01					# in a BPDU's flags


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("ring_root: no passwordless sudo, skipped")
        return 0
    ring, root = Ring(a.image, a.rtlsim, [("a.2", "d.2")]), "d"

    def settings():
        for sw in "abcd":
            ring.fw[sw].config(f"ip {IP[sw]}", f"stp prio {PRIO[sw]}", "stp on")

    def beats():
        """Each switch sends every 2 seconds from the moment on that spanning tree is turned on there"""
        begun = time.monotonic()
        for i, sw in enumerate("acb"):
            time.sleep(max(0, begun + i * HELLO / 3 - time.monotonic()))
            ring.fw[sw].config("stp off")
            ring.fw[sw].config("stp on")
        for e in ring.ears.values():
            e.heard.clear()

    def shut():
        """The ends that don't forward"""
        return sorted(e for e, state in ring.states().items() if state != FORWARDING)

    def rests():
        """Whether the right end is shut and nothing else, and each cable's last four BPDUs name the right root and speak of no change:
        they are 2 seconds apart, and what a switch heard before counts for 6"""
        said = PRIO[root] << 60 | int(ring.mac[root].replace(":", ""), 16)
        return all([(r, f & CHANGE) for _, f, r, _ in e.heard[-4:]] == [(said, 0)] * 4 for e in ring.ears.values()) and shut() == [SHUT[root]]

    def comes_to_rest(what, begun, after_one=False):
        t = time.monotonic()
        rest = until(rests)
        check(rest, f"{what}: {root} is the root, and after {time.monotonic() - t:.1f} s {', '.join(shut()) or 'no end'} is shut")
        (still, text), (seconds, who) = ring.no_loop(begun, after_one), ring.longest(begun)
        check(still, "  " + text)
        check(seconds <= LONGEST, f"  nobody does without for long: {who} for {seconds:.1f} s")
        odd = ring.odd()
        check(not odd, f"  each broadcast gets to each other host once from then on {odd or ''}")
        return rest

    try:
        ring.start(settings)
        beats()
        if not comes_to_rest("the whole ring", ring.now(), after_one=True):		# while spanning tree was off at one
            return 1
        for what, prio, root in STEPS:
            said = len(ring.ears["b-c"].heard)
            until(lambda: len(ring.ears["b-c"].heard) > said)
            begun = ring.now()
            if prio is None:
                ring.net.link("d.2", False)
                ring.net.labs.pop("d").stop()
            else:
                PRIO["c"] = prio
                ring.fw["c"].config(f"stp prio {prio}")
            comes_to_rest(what, begun)
    finally:
        ring.stop()
    print("test_ring_root: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

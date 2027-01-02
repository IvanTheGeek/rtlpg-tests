#!/usr/bin/env python3
"""test_ring_start.py - spanning tree starts at one switch of a ring while the cables are in.

    net/test_ring_start.py IMAGE [--rtlsim build/rtlsim]

The ring of net/ring.py: switches a, b and c, a cable between each two of them, and a host on each one. A BPDU goes out every 10
seconds, the longest there is. Right after a and b have sent theirs, spanning tree is turned off and on again at c. Neither of
the others will be heard before its next turn, and a port that hears nothing for 3 seconds opens, as for a computer. So c has
to speak up at once, and they answer. From then on
- there is no loop, which would bring each broadcast of a host back to it. RTLPlayground's firmware of 2026-12-29 waits for its
  own turn, and has one of about 7 seconds;
- no host has to do without another one's broadcasts for 2 seconds;
- the right end is shut, as before, and each broadcast gets to each other host once.
Needs sudo; skipped without it.
"""
import argparse, os, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
from ring import FORWARDING, IP, Ring
from waits import until

failures = 0
PRIO = {"a": 2, "b": 4, "c": 8}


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
        print("ring_start: no passwordless sudo, skipped")
        return 0
    ring = Ring(a.image, a.rtlsim)

    def settings():
        for sw in "abc":
            ring.fw[sw].config(f"ip {IP[sw]}", f"stp prio {PRIO[sw]}", "stp maxage 22", "stp hello 10", "stp on")
        ring.fw["c"].config("stp port 4 edge on")	# h3's, which else opens 3 s after the start

    def shut():
        """The ends that don't forward"""
        return sorted(e for e, state in ring.states().items() if state != FORWARDING)

    def sent(since):
        """Whether both a and b have sent c a BPDU since then"""
        return all(any(near and when > since for near, *_, when in ring.ears[c].heard) for c in ("c-a", "b-c"))

    try:
        ring.start(settings)
        check(until(lambda: shut() == ["c.2"]), f"the whole ring: {', '.join(shut()) or 'no end'} is shut")
        if failures:
            return 1
        ring.odd()		# the hosts are there
        until(lambda: sent(time.monotonic() - 2))
        t = time.monotonic()
        for line in "stp off", "stp on":
            ring.fw["c"].config(line)
        begun = ring.now()		# in between there was a loop, and its last frames can still be under way
        check(until(lambda: sent(t + 5)), f"spanning tree starts anew at c: a's and b's next turns come within {time.monotonic() - t:.1f} s")
        (still, text), (seconds, who) = ring.no_loop(begun, after_one=True), ring.longest(begun)
        check(still, text)
        check(seconds < 2, f"nobody does without for long: {who} for {seconds:.1f} s")
        check(until(lambda: shut() == ["c.2"]), f"then {', '.join(shut()) or 'no end'} is shut")
        odd = ring.odd()
        check(not odd, f"each broadcast gets to each other host once {odd or ''}")
    finally:
        ring.stop()
    print("test_ring_start: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""test_ring.py - three switches in a ring, and spanning tree on.

    net/test_ring.py IMAGE [--rtlsim build/rtlsim]

The ring of net/ring.py: switches a, b and c, a cable between each two of them, and a host on each one. a is the root and b
the next best one, so spanning tree shuts the cable between b and c, at c's end. Each cable is pulled and put back, one after
the other, and then both of a's at once, so that b takes over as the root. Each time spanning tree comes to rest, and once no
BPDU speaks of a change any more:
- that one end is shut if all three cables are in, and nothing is if one is out;
- a host's broadcast gets to each other one once, and a frame for one of them arrives though that one has said nothing since
  the change: no switch looks for it where it was before. These frames come from addresses that aren't the hosts' own;
- each host reaches the other hosts and all three switches.
A cable that is pulled costs nobody more than 0.3 seconds of another one's broadcasts.
The spare cable's own way out and back costs nobody a broadcast. There is never a loop, which would bring each broadcast back
to its sender. One or two may come back while ports change. And an end that is to open doesn't wait: it opens once the other one
has agreed, though it was the way to the root a few seconds before, and never by way of "learning", where it would spend 15 s.
Needs sudo; skipped without it.
"""
import argparse, os, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
from ring import CABLES, FORWARDING, IP, LEARNING, Ring
from waits import until

failures = 0
PRIO = {"a": 2, "b": 4, "c": 8}
CHANGE, PROPOSAL, AGREEMENT = 0x01, 0x02, 0x40	# a BPDU's flags
LONGEST = 0.3					# seconds without another host's broadcasts
STEPS = [("c-a",), (), ("a-b",), (), ("b-c",), (), ("c-a", "a-b"), ()]		# the cables that are out


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def asks(bpdus):
    """How often each end proposed again, and the other one had agreed since its last BPDU: the far end, and the one listened at"""
    again, agreed = [0, 0], [False, False]
    for near, flags, *_ in bpdus:
        again[near] += agreed[near] and bool(flags & PROPOSAL)
        agreed[near] = False
        if flags & AGREEMENT:
            agreed[not near] = True
    return again


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("ring: no passwordless sudo, skipped")
        return 0
    ring = Ring(a.image, a.rtlsim)
    what, late = "the whole ring", []		# what is being tried, and the ends that waited

    def settings():		# a BPDU every second: a change is over sooner
        for sw in "abc":
            ring.fw[sw].config(f"ip {IP[sw]}", f"stp prio {PRIO[sw]}", "stp hello 1", "stp on")

    def shut():
        """The ends that don't forward"""
        state = ring.states()
        late.extend(x for x in (f"{e} learned with {what}" for e in state if state[e] == LEARNING and e[2] != "4") if x not in late)
        return sorted(e for e in state if state[e] != FORWARDING)

    def rests():
        """Whether the spare cable is shut, at the end that has to be, and nothing else. Its other end may still ask"""
        return shut() in ([[]] if ring.out else [["c.2"], ["b.2", "c.2"]])

    def over(since):
        """The last two BPDUs on each cable speak of no change, and came since then"""
        return all(len(e.heard) > since[c] + 1 and not any(f & CHANGE for _, f, *_ in e.heard[-2:]) for c, e in ring.ears.items() if c not in ring.out)

    def lost(since):
        """Which hosts missed a broadcast that another one has sent since then, or got it twice"""
        return [f"{h} to {to}: {t.count(0)} lost, {len(t) - t.count(0) - t.count(1)} twice, of {len(t)}"
                for (h, to), t in ring.times(since).items() if set(t) - {1}]

    def comes_to_rest(begun=None):
        t = time.monotonic()
        rest = until(rests)
        check(rest, f"{what}: after {time.monotonic() - t:.1f} s {', '.join(shut()) or 'no end'} is shut")
        if rest:
            heard = {c: len(e.heard) for c, e in ring.ears.items()}
            until(lambda: over(heard) and rests())
        now = ring.now()
        frames = ring.unseen()
        once = lost(begun or now)
        check(not once, f"  each broadcast gets to each other host once {once or ''}")
        check(not frames, f"  a frame for a silent host arrives {frames or ''}")
        alone = ring.unreached()
        check(not alone, f"  each host reaches the other hosts and the switches {alone or ''}")
        until(lambda: shut() == ([] if ring.out else ["c.2"]))
        return rest

    try:
        ring.start(settings)
        if not comes_to_rest():
            return 1
        for cables in STEPS:
            what = f"{' and '.join(cables or ring.out)} {'pulled' if cables else 'back'}"
            begun, heard = ring.now(), {c: len(e.heard) for c, e in ring.ears.items()}
            for c in cables or ring.out:
                ring.net.link(CABLES[c][0], not cables)
            ring.out = cables
            comes_to_rest(begun if what[:3] == "b-c" else None)
            if cables:
                seconds, who = ring.longest(begun)
                check(seconds <= LONGEST, f"  nobody does without for long: {who} for {seconds:.2f} s")
            for c, e in ring.ears.items():
                late += [f"{end} asked {n} times more with {what}" for end, n in zip(CABLES[c], asks(e.heard[heard[c]:])) if n > 2]
        check(*ring.no_loop())
        check(not late, f"an end that is to open does so at once {late or ''}")
    finally:
        ring.stop()
    print("test_ring: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

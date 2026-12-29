#!/usr/bin/env python3
"""test_waits.py - how the tests wait for a thing to happen, waits.py:

- until() asks again and again, says what the answer was, and gives up after
  the time it was given. After that it waits a tenth as long.
- becomes() says what was read: what's wanted, or the last.
- settled() pings until the switch answers. Only then Open vSwitch forgets
  what it remembers of the old rules. Without an answer the test ends.

    python3 lib/test_waits.py

No firmware, no rtlsim and no Open vSwitch: a few lines of Python are in their
places, and in the clock's. Exit 0 when every check passes.
"""
import os, sys, tempfile, types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import waits
from waits import becomes, settled, until

failures = 0


class Clock:
    """In time's place. It goes on only while somebody sleeps, so a busy machine changes nothing here"""
    now = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def took(f, *a):
    """What f says, and after how many seconds"""
    t = waits.time.now
    return f(*a), round(waits.time.now - t)


def switch(*answers):
    """settled() with a switch that answers the pings so, and then no more: what it did, in order"""
    did, answers = [], list(answers)

    def ping(*cmd, check):
        did.append(" ".join(cmd[:4] + cmd[-1:]))
        waits.time.sleep(0 if (ok := bool(answers) and answers.pop(0)) else 10)		# as its -w 10
        return types.SimpleNamespace(returncode=int(not ok))
    waits.sudo = ping
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "vswitchd.pid"), "w") as f:
            f.write("77\n")
        lab = types.SimpleNamespace(dir=d, ovs=types.SimpleNamespace(run=lambda *cmd: did.append(" ".join(cmd).replace(d, "DIR"))))
        try:
            settled(lab, "h1", "192.0.2.1")
        except RuntimeError as e:
            did.append(f"error: {e}")
    return did


def main():
    waits.time = Clock()
    answers = iter([None, 0, "", ["it"], "later"])
    got = took(until, lambda: "yes"), until(lambda: next(answers))
    check(got == (("yes", 0), ["it"]), f"until() asks at once, and until the answer is yes: that is what it says {got}")
    t = waits.time.now
    got = until(lambda: waits.time.now > t + 58), waits.given_up
    check(got == (True, False), f"for a minute, if not told otherwise {got}")
    reads = iter([1, 5, 0, 7])
    got = becomes(lambda: next(reads), 0)
    check(got == 0, f"becomes() reads until it has what's wanted, a 0 as well ({got})")

    ping, purge = "ip netns exec h1 192.0.2.1", "ovs-appctl -t DIR/ovs-vswitchd.77.ctl revalidator/purge"
    got = switch(False, False, True)
    check(got == [ping, ping, ping, purge], f"settled(): two pings lost, the third answered, and then Open vSwitch forgets {got}")

    got = took(until, lambda: [], 30), waits.given_up
    check(got == (([], 30), True), f"never a yes: until() gives up after the 30 s that it was given, and says the last answer {got}")
    reads = iter(range(1000))
    got = took(becomes, lambda: next(reads), -1), took(becomes, lambda: "no", "yes", 300)
    check(got[0][0] > 10 and got[0][1] == 6 and got[1] == ("no", 30), f"from then on a wait takes a tenth, and becomes() says what it read last {got}")
    waits.given_up = False
    got = switch()
    check(got[:-1] == [ping] * (len(got) - 1) and got[-1].startswith("error: ") and "h1" in got[-1] and "192.0.2.1" in got[-1],
          f"settled(), and no answer: an error says so, and Open vSwitch isn't asked to forget ({len(got) - 1} pings, {got[-1]!r})")
    print(f"test_waits: {'ALL PASS' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

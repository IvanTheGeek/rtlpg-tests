#!/usr/bin/env python3
"""test_uip_hardening.py - a crafted TCP SYN must not hang the main loop.

    net/test_uip_hardening.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

uip_process() walks the TCP options of an incoming SYN with an 8-bit cursor
and once advanced it by an attacker-controlled option length with no bound. A
crafted option list wraps the cursor instead of ending the walk, or leaves it
where it is, so the loop never terminates and the firmware's single main loop
never returns - ping, ARP and the console all stop. One SYN to the web server
(port 80) was a remote denial of service.

So each crafted list gets its SYN-ACK: the walk came to its end. Firmware that
hangs says nothing more, or starts again if it has a watchdog, and the test
ends there.

Then what the walk is for, the size of the segments that the caller takes, and
three ways to get it wrong. A SYN that names no size gets the usual one: not
the last caller's, and not two bytes that lie behind its options. With a size
of 0 the switch could never send, and its only connection would be taken until
it gives up.

(The urgent-pointer out-of-bounds, CVE-2020-17437, is a separate bug with its
own proof in test_cve_2020_17437.py.)
"""
import argparse, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
from handmade import ACK, PSH, Call, plugged_in, runs_on

GET = b"GET / HTTP/1.1\r\n\r\n"		# its answer is longer than 16 bytes
# NOP is 01, END 00, MSS 02 04 and the size; 03 stands for any option with a length
CRAFTED = (("a length of 255, that takes an 8-bit cursor back to the start", "01 03 ff 00"),
           ("a length of 0, that leaves the cursor where it is", "03 00 00 00"),
           ("a length of 1, less than the option's own two bytes", "03 01 03 01"),
           ("an option longer than what is left", "01 03 04 00"),
           ("an option without a length, at the very end", "01 01 01 03"))
# what the SYN has, its options, the data behind them, and whether 16 is the size
SIZES = (("a size of 16 behind other options", "01 01 08 0a 00 00 00 01 00 00 00 00 02 04 00 10", "", True),
         ("no options, after a caller who took 16", "", "", False),
         ("a size of 0", "02 04 00 00", "", False),
         ("the size's option cut off, and a 16 behind the options", "01 01 02 04", "00 10", False))
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond
    return cond


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()

    with plugged_in(a) as (c, p):
        for what, options in CRAFTED:
            call = Call(p, bytes.fromhex(options))
            if not check(call.open, f"a SYN whose options have {what}: the walk ends, and the SYN gets its answer"):
                break
            call.hang_up()
        else:
            for what, options, data, small in SIZES:
                call = Call(p, bytes.fromhex(options), bytes.fromhex(data))
                call.say(PSH | ACK, GET)
                page = call.hears(lambda s: s.data)
                call.hang_up()
                n = len(page.data) if page else 0
                check(0 < n <= 16 if small else n > 16, f"a SYN with {what}: the page comes in "
                      f"{'segments of that size' if small else 'larger segments'} (the first has {n} bytes)")
        check(runs_on(c, p), "the switch still answers a ping, and hasn't started again")

    print(f"test_uip_hardening: {'ALL PASS' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

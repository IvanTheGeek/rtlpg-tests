#!/usr/bin/env python3
"""test_cve_2020_17437.py - TCP urgent-pointer out-of-bounds in uIP.

    net/test_cve_2020_17437.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

CVE-2020-17437 (uIP 1.0, CVSS 8.2, AMNESIA:33). With UIP_URGDATA == 0 (how
this firmware is built) uip_process() once handled a URG segment by advancing
uip_appdata and reducing uip_len by the urgent-pointer value with no bound:

    uip_appdata += (urgp[0] << 8) | urgp[1];
    uip_len     -= (urgp[0] << 8) | urgp[1];

So on an established connection a segment whose urgent pointer exceeds its
payload underflowed uip_len. uip_process() then did uip_add_rcv_nxt(uip_len),
acknowledging tens of thousands of bytes never received, and handed the
application a pointer/length outside uip_buf.

The proof needs no out-of-bounds memory watch: it reads the acknowledgement
number the switch returns. We open a real connection to the web server, then
send a 1-byte segment with URG set and urgent pointer 2 (one past the
payload). Unpatched, the switch's rcv_nxt jumps by 65535 and its ACK leaps by
that much; patched, the urgent pointer is ignored and the byte is delivered
inline (RFC 6093), so rcv_nxt advances by just that byte.

A pointer inside the payload did harm, too: the bytes before it never reached
the web server, and the switch didn't acknowledge them. So a whole request
whose first bytes are urgent has to get its page, like any other.
"""
import argparse, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
from handmade import ACK, PSH, URG, Call, plugged_in, runs_on

GET = b"GET / HTTP/1.1\r\n\r\n"
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()

    with plugged_in(a) as (c, p):
        call = Call(p)
        call.say(ACK | URG, b"A", urgent=2)
        n = call.taken(call.hears(call.taken))
        call.hang_up()
        check(n == 1, f"1 byte with the urgent pointer at 2: the switch has got 1 byte (it says {n}; 65535 is the unbounded subtraction)")

        call = Call(p)
        call.say(PSH | ACK | URG, GET, urgent=4)
        page = call.hears(lambda s: s.data)
        call.hang_up()
        check(page and page.data.startswith(b"HTTP/1.") and call.taken(page) == len(GET),
              f"a request with its first 4 bytes urgent: the switch has got all {len(GET)} (it says {call.taken(page)}), and sends the page")

        check(runs_on(c, p), "the switch still answers a ping, and hasn't started again")

    print(f"test_cve_2020_17437: {'ALL PASS' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""test_tcp_data_offset.py - a TCP header that lies about its length, in uIP.

    net/test_tcp_data_offset.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

uip_process() computes the TCP payload length as
    uip_len = uip_len - (data_offset * 4) - UIP_IPH_LEN;
and once didn't check that the claimed header fits the received bytes. A
segment with data offset 15 (a 60-byte header) but only a few bytes of payload
underflowed uip_len to ~65500, so the stack uip_add_rcv_nxt()ed data it never
received and handed the application uip_appdata past the end of uip_buf.

Like CVE-2020-17437, the proof reads the acknowledgement number back: open a
connection to the web server, send a 1-byte segment that claims data offset
15, then an ordinary byte. The switch drops the first and acknowledges the
second: 1 byte. Unpatched, it acknowledges ~65500.

The other way round, a data offset below 5 (shorter than the 20-byte base
header) makes uip_len longer than the segment: 4 bytes sent with data offset 4
were acknowledged as 8. That segment has to be dropped, too.

A SYN has no data to count, but the options that its header claims are read: a
header longer than the packet had the switch read bytes that never arrived. So
such a SYN gets no answer, and the ordinary one right behind it does.
"""
import argparse, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
from handmade import ACK, RST, SYN, Call, hears, plugged_in, runs_on, segment

LONGER, SHORTER = "a header of 60 bytes in a packet that has less", "a header of 16 bytes, less than any has"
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
        for what, words, data in ((LONGER, 15, b"A"), (SHORTER, 4, b"abcd")):
            call = Call(p)
            call.say(ACK, data, words=words)
            call.say(ACK, b"A")		# an ordinary byte: its ACK shows where rcv_nxt stands
            n = call.taken(call.hears(call.taken))
            call.hang_up()
            check(n == 1, f"on a connection, {what}: dropped, and the byte after it is the first that the switch has got (it says {n})")

        for what, words in ((LONGER, 15), (SHORTER, 4)):
            odd, ordinary = next(Call.ports), next(Call.ports)
            p.send(segment(odd, 1000, 0, SYN, words=words))
            p.send(segment(ordinary, 1000, 0, SYN))
            first = hears(p, lambda s: s.port in (odd, ordinary))
            if first:
                p.send(segment(first.port, 1001, 0, RST))
            check(first and first.port == ordinary, f"a SYN with {what}: dropped, and the one after it gets the answer")

        check(runs_on(c, p), "the switch still answers a ping, and hasn't started again")

    print(f"test_tcp_data_offset: {'ALL PASS' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

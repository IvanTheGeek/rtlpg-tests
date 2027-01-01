#!/usr/bin/env python3
"""test_packet_length.py - a packet that says it is longer than it is, in uIP.

    net/test_packet_length.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

An IP packet says how long it is. uip_process() once compared that with the
length of the whole frame, its Ethernet header and the chip's tag included, so
a packet could say 26 bytes more than it had. The answer to such a ping has
them: what was behind its end in uip_buf, mostly from an earlier packet, and
that can be somebody else's. The switch has to drop it, and the ping right
after it is the first to get an answer.

A frame can also go on behind its packet, and every short one does. That is no
part of a ping, and doesn't come back with it.

A UDP packet that ends inside its own header once counted as one with about
65500 bytes of data, for whoever waits for one. So the switch looks for a DHCP
server here, and gets offers in packets that end before they do: inside the
UDP header, and then inside the DHCP message, where the client itself has to
look. What it isn't told is still in the frame, behind the packet's end. Each
offer has an address of its own, and the one in the whole packet after them is
the only one that the switch may ask for, and then has.
"""
import argparse, os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import fwcli
import paths
import test_nic
from handmade import ping, plugged_in, runs_on
from test_nic import csum, eth, ipv4
from waits import until

DATA = b"rtlsim" * 10
KIND, ADDRESS = 284, b"\x32\x04"		# in a DHCP frame: what its first option says it is, and the option with the address it asks for
DISCOVER, OFFER, REQUEST, ACK = b"\1", b"\2", b"\3", b"\5"
SHORT = {"20, 24 and 27 bytes, which end inside their UDP header": (20, 24, 27),
         "28, 100 and 268 bytes, which end inside the DHCP message": (28, 100, 268)}
WHOLE = 100		# the last byte of the address in the whole packet
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def says(length, frame):
    """The frame, but its IP header says this length"""
    h = frame[14:16] + struct.pack("!H", length) + frame[18:24] + bytes(2) + frame[26:34]
    return frame[:14] + h[:10] + struct.pack("!H", 0xffff ^ csum(h)) + h[12:] + frame[34:]


def server(discover, kind, last):
    """What a DHCP server says to the switch, which looks for one: that it can have the address that ends in `last`, or has it"""
    ours = test_nic.PEER_IP
    dhcp = (b"\x02" + discover[43:58] + ours[:3] + bytes([last]) + ours + bytes(4) + discover[70:86] + bytes(192) + discover[278:282]
            + b"\x35\x01" + kind + b"\x36\x04" + ours + b"\x01\x04\xff\xff\xff\x00" + b"\x33\x04\x00\x00\x0e\x10" + b"\xff")
    return eth(test_nic.SWITCH_MAC, 0x0800, ipv4(17, struct.pack("!HHHH", 67, 68, 8 + len(dhcp), 0) + dhcp))


def says_dhcp(kind):
    return lambda f: f[23] == 17 and f[KIND:KIND + 1] == kind


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()

    with plugged_in(a) as (c, p):
        for more in ("1 byte", "26 bytes", "1000 bytes"):
            (earlier, its), (odd, odds), (honest, other) = ping(b"EARLIER " * 30), ping(DATA), ping(DATA)
            p.send(earlier)
            until(lambda: p.reply(0x0800, its, timeout=1))
            p.send(says(len(odd) - 14 + int(more.split()[0]), odd))
            p.send(honest)
            f = until(lambda: p.reply(0x0800, lambda f: odds(f) or other(f), timeout=1))
            check(f and other(f), f"a ping that says it has {more} more than it does: dropped, and the one after it gets the answer"
                  + (f" (it comes back with {f[len(odd):]})" if f and odds(f) else ""))

        frame, answer = ping(DATA)
        p.send(frame + b"BEHIND" * 7)
        f = until(lambda: p.reply(0x0800, answer, timeout=1))
        check(f and f[42:] == DATA, "a ping whose frame goes on for 42 bytes: it comes back without them"
              + (f" (with {len(f) - len(frame)})" if f and f[42:] != DATA else ""))

        fw = fwcli.FwCli(fwcli.console_sender(c))
        for what, lengths in SHORT.items():
            fw.config("ip dhcp")
            discover = until(lambda: p.reply(0x0800, says_dhcp(DISCOVER), timeout=1))
            short = dict(enumerate(lengths, 10))		# the last byte of each one's address, and its length
            for last, length in short.items():
                p.send(says(length, server(discover, OFFER, last)))
            p.send(server(discover, OFFER, WHOLE))
            f = until(lambda: p.reply(0x0800, says_dhcp(REQUEST), timeout=1))
            got = f and f[f.index(ADDRESS, KIND) + 5]
            check(got == WHOLE, f"DHCP offers in packets of {what}: dropped, and the switch asks for the address in the whole one"
                  + (f" (it asks for that in the one of {short[got]})" if got in short else ""))
            p.send(server(discover, ACK, WHOLE))
        test_nic.SWITCH_IP = test_nic.PEER_IP[:3] + bytes([WHOLE])
        check(runs_on(c, p), "the switch answers a ping at the address that it got, and hasn't started again")

    print(f"test_packet_length: {'ALL PASS' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

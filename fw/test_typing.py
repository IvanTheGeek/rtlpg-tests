#!/usr/bin/env python3
"""test_typing.py - a line that is typed fast, or pasted, comes into the CLI whole.

    fw/test_typing.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The firmware keeps the characters that its UART receives in a ring until its
main loop comes by: 16 of them on compact-layout, 256 on main. At the serial
line's 115200 baud the loop keeps up with that. Lines of up to 120 characters,
each sent at once, have to come back as they were typed.

One line is typed the moment that the first prompt is there, on a switch with a
peer on its wire, whose clock goes with ours. The loop is busy with the new link
then, and the line has 16 characters with its Enter: compact-layout's ring, once
round, looks empty.
"""
import argparse, json, os, socket, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
from console import Console, PROMPT
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def typed(c, n, when=""):
    """A line of n characters, typed: do they all come back, in order?"""
    line, start = ("nothing" + "0123456789" * 12)[:n], len(c.log)
    c.send(line)
    c.expect(PROMPT, 60)
    said = iter(c.log[start:])		# the firmware may say something of its own in between
    whole = all(x in said for x in line.encode())
    check(whole, f"a line of {n} characters{when} comes in whole{'' if whole else f'; not: {c.log[start:]}'}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    board = ["--board", a.board] if a.board else []
    port = [p for p in json.load(open(a.board))["ports"] if "sfp" not in p][0]["phys"] if a.board else 4
    with tempfile.TemporaryDirectory(prefix="rtlsim-typing-") as d, socket.socket(socket.AF_UNIX) as peer:
        wire = os.path.join(d, "nic.sock")
        wired = Console(a.rtlsim, a.image, [*board, "--nic", wire, "--nic-port", str(port)])
        c = Console(a.rtlsim, a.image, board)
        try:
            while peer.connect_ex(wire) and wired.p.poll() is None:		# from its start on, or the boot is over
                time.sleep(0.001)
            check(c.expect(PROMPT, 60), "boots to the prompt")
            c.expect(b"no more", 1)		# what the boot still prints
            for n in (15, 40, 80, 120):
                typed(c, n)
            check(wired.expect(PROMPT, 60), "boots to the prompt with a peer on the wire")
            typed(wired, 15, " at the first prompt")
        finally:
            c.close()
            wired.close()
    print("test_typing: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

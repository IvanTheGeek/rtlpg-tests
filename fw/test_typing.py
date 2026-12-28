#!/usr/bin/env python3
"""test_typing.py - a line that is typed fast, or pasted, comes into the CLI whole.

    fw/test_typing.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The firmware keeps the characters that its UART receives in a ring until its
main loop comes by: 16 of them on compact-layout, 256 on main. At the serial
line's 115200 baud the loop keeps up with that. Lines of up to 120 characters,
each sent at once, have to come back as they were typed.
"""
import argparse, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
from console import Console, PROMPT


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    failures = 0
    c = Console(a.rtlsim, a.image, ["--board", a.board] if a.board else [])
    try:
        up = c.expect(PROMPT, 30)
        c.expect(b"no more", 1)		# what the boot still prints
        for n in (15, 40, 80, 120) if up else ():
            line, start = ("nothing" + "0123456789" * 12)[:n].encode(), len(c.log)
            c.send(line.decode())
            c.expect(PROMPT, 10)
            echo = c.log[start:].lstrip(b"\n").split(b"\n")[0]
            print(("PASS  " if echo == line else "FAIL  ") + f"a line of {n} characters: {len(echo)} came in{'' if echo == line else f', {echo}'}")
            failures += echo != line
    finally:
        c.close()
    if not up:
        print("FAIL  no prompt")
        failures += 1
    print("test_typing: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

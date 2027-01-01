#!/usr/bin/env python3
"""test_board.py - a board file says the same of a switch as the firmware that is built for it, in rtlsim --control.

    fw/test_board.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

A file in the simulator's boards/ has what is on the board, and the firmware has
its own table of the same: which port of the chip is which at the front, where
the cages are, and how their pins and their I2C bus are wired. Where the two
differ, a cable is in another port than the firmware says. So:
- the firmware's list has the file's front ports, and none has a link;
- a cable goes into one after the other, with a module if it is a cage: the
  firmware has a link there, and nowhere else, and it has read the module;
- it finds the flash as large as the file has it. RTLPlayground's firmware can't
  be updated from its web page with less than 1 MB.
It is for a new file above all: make core FW_MACHINE=... FW_BOARD=...
"""
import argparse, json, os, re, subprocess, sys, tempfile
from test_port_status import Bench, PROMPT, fwcli, paths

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
    board = json.load(open(a.board or os.path.join(paths.OVS, "boards/swgt024_v2_0_unmanaged.json")))	# rtlsim's default
    with tempfile.TemporaryDirectory() as d:
        subprocess.run([sys.executable, os.path.join(paths.OVS, "tools/mksfp.py"), f"{d}/module"], check=True)
        module = open(f"{d}/module", "rb").read()		# a 10G one, of the brand RTLSIM
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim)
    try:
        boot = b.wait_uart(PROMPT, 30_000_000) or ""
        b.advance(b.now + 10_000)
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 3_000_000)[1], a.board)

        def links():
            """{front port: whether it has a link}"""
            return {k.split(".")[2]: v == "up" for k, v in fw.read("stat").items() if re.fullmatch(r"state\.port\.\w+\.link", k)}

        def up():
            """The front ports with a link, 3 s from now, and what the firmware said meanwhile"""
            b.advance(b.now + 3_000_000)
            said = b.pending()
            return [f for f, v in links().items() if v], said

        fronts = [p["front"] for p in board["ports"]]
        check(sorted(links()) == sorted(fronts) and not up()[0], f"front ports {' '.join(fronts)}, and no link: so it is with the firmware {links()}")
        wrong = []
        for p in board["ports"]:
            speed = "10g" if "sfp" in p else p.get("speed", "2g5")
            if "sfp" in p:
                b.sfp(p["sfp"]["slot"], module)
            b.link(p["phys"], True, speed)
            there, said = up()
            read = "sfp" not in p or "RTLSIM" in said
            if "sfp" in p:
                b.sfp(p["sfp"]["slot"], None)
            b.link(p["phys"], False)
            after = up()[0]
            if there != [p["front"]] or not read or after:
                wrong.append(f"{p['front']}{' (a cage)' if 'sfp' in p else ''}: a link at {there or 'none'}"
                             + ("" if read else ", its module not read") + (f", and out again at {after}" if after else ""))
        check(not wrong, f"a cable in each, one after the other: a link there and nowhere else{'; not so: ' if wrong else ''}{'; '.join(wrong)}")
        size = {"K": 10, "M": 20}[board["flash"]["size"][-1]], int(board["flash"]["size"][:-1])
        seen = re.search(r"Capacity: +0x([0-9a-f]+)", boot)
        check(seen and 1 << int(seen[1], 16) == size[1] << size[0], f"{board['flash']['size']} of flash, and so the firmware finds it ({seen and seen[0]})")
    finally:
        b.close()
    print("test_board: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

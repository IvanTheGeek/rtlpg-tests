#!/usr/bin/env python3
"""test_unsaved.py - a restart forgets what nobody saved, in rtlsim --control.

    fw/test_unsaved.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

A mirror, a VLAN, a LAG, a storm limit and more at the CLI, a copper port at
100 Mbit/s too; the chip's ageing time, which the firmware has no command for,
by regset; and a computer that the switch has heard. Then the firmware's own
restart, `reset`, or `do sys.reset` on an object-model image:
- none of it was saved: every register and table of the chip, and of the PHYs,
  is as after a restart without them. An RTL8372 was seen to forget such
  settings, also those in registers that its firmware doesn't write at its
  start, and a port that was set to 100 Mbit/s was back at 2.5G;
- saved, the settings are back, and nothing else is: neither the computer nor
  the ageing time. Only on an object-model image, which has `save` at its CLI:
  net/test_update.py has a setting saved from the web page of either.
The port has its PHY in the switch chip. An RTL8373 has an RTL8224 for its first
four, which a reset of the switch chip doesn't reach. If the board file names
the pin that resets it, and so the firmware does, one of those is set as well.
"""
import argparse, json, os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../oldnew"))
from bench import Bench, PROMPT
import fwcli

SETTINGS = ("mirror 3 2", "vlan 10 1t 2", "pvid 2 10", "isolate 1 2", "mtu 3 5000", "storm 1 bcast 100 pps", "bw out 2 0200", "lag 1 3 4", "igmp on")
AGEING = "5354"
WORK = "5cac", "5cb8"		# a table's last command and what it wrote: they stay from the settings, too, but aren't one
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
    copper = {p["phys"]: p["front"] for p in board["ports"] if "sfp" not in p}
    slow = [next(p for p in copper if p in range(4, 8))]
    if any(c["type"] == "rtl8224" and "reset_gpio" in c for c in board.get("chips", [])):
        slow.append(next(p for p in copper if p in range(4)))
    settings = [*SETTINGS, *(f"port {copper[p]} 100m full" for p in slow)]
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim)

    def state():
        """The registers of the chip, and of its PHYs as 4.07.0010, and its tables"""
        regs = {m[1]: m[2] for m in map(re.compile(r"[rp] ([0-9a-f.]+) ([0-9a-f]+)").match, b.reg_dump()) if m}
        return {**regs, **{f"{t} {l.split()[0]}": l for t in ("vlan", "l2") for l in b.table(t)}}

    def differs(was, now):
        return {k: (was.get(k), now.get(k)) for k in sorted({*was, *now}) if was.get(k) != now.get(k)}

    def boot():
        if b.wait_uart(PROMPT, b.now + 30_000_000) is None:
            sys.exit("test_unsaved: no prompt")
        b.advance(b.now + 5_000_000)		# until what it does after that is done, as in every boot

    try:
        for p in copper:
            b.link(p, True, "1g")
        boot()
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 5_000_000)[1], a.board)

        def restart():
            b.sim.uart_write(("do sys.reset" if fw.om else "reset") + "\r")
            b.advance(b.now + 300_000)
            b.pending()				# up to there it is the old boot's, a prompt too
            boot()

        def make():
            """What the settings change, and what the ageing time and the computer do"""
            for line in settings:
                fw.config(line)
                if line.startswith("port "):
                    b.advance(b.now + 3_000_000)	# its link goes and comes, and the firmware tells of it: what is typed meanwhile can get lost
            now = state()
            fw.send(f"regset {AGEING} 00000123")
            b.sim.nic_inject(next(iter(copper)), b"\xff" * 6 + bytes.fromhex("020000000001") + b"\x88\xb5" + bytes(46))
            b.advance(b.now + 1_000_000)
            return differs(before, now), differs(now, state())
        restart()		# a board's other chips, such as an RTL8224, keep their registers, and the firmware notes what it finds there
        before = state()
        made, more = make()
        offers = [f"{p}.07.0010" for p in slow]
        check(len(made) >= 20 + 4 * len(slow) and {"vlan 00a", *offers} <= {*made} and AGEING in more and any(k.startswith("l2") for k in more),
              f"{len(settings)} settings, the ageing time and a computer: {len(made)} and {len(more)} registers and entries are new or another")
        restart()
        left = differs(before, state())
        check(left == {}, f"a restart, nothing saved: all as it was before them {left or ''}")

        if fw.om:
            made, _ = make()
            fw.send("save")
            restart()
            now = differs(before, state())
            wrong = {k: (made.get(k), now.get(k)) for k in sorted({*made, *now} - {*WORK}) if made.get(k) != now.get(k)}
            check(wrong == {}, f"saved, and a restart: the settings are back, and neither the ageing time nor the computer {wrong or ''}")
    finally:
        b.close()
    print("test_unsaved: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

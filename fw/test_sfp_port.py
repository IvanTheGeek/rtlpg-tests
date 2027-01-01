#!/usr/bin/env python3
"""test_sfp_port.py - an SFP cage's port has a link once the firmware has set its module up, in rtlsim --control.

    fw/test_sfp_port.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The chip reaches a module by a SerDes, and the firmware gives that the mode for
the module (SDS_MODES, 0x7b20; 0x1f is off). There is a cable in every cage from
the start, with 10G at its other end. For each cage in turn:
- empty, its port has no link: some firmwares leave the SerDes on then, at 1G;
- a 10G module in it: the port gets its link once the firmware has read the
  module: the console has the module's name first;
- the SerDes switched off by its register, as by a build that forgets it, or
  one for another board: the firmware sees the link go, and come back with
  the mode;
- the port's speed set to each that there is: a link at 10G, the other end's,
  and none at the others, until the other end has that speed as well. So did an
  RTL8372 with a DAC between two of its cages;
- the module pulled: no link;
- one for each speed, and a cable whose other end has the speed that the module
  is made for: a link, at that speed. A firmware that takes a module for another
  kind has none.
The other cage's port stays as it is meanwhile. And a speed that there isn't:
RTLPlayground's own firmware answers how its command goes, which has to have the
command's name and every speed that it takes.

An image for another revision of a board, whose cages are wired otherwise,
never finds the modules, and fails here: their SerDes stay off.
"""
import argparse, json, os, re, sys
from test_port_status import Bench, PROMPT, fwcli, paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
import mksfp

SDS_MODES, OFF = "7b20", 0x1f
SPEEDS = "100m", "1g", "2g5", "10g"
SHIFT = {3: 0, 8: 5}		# physical port: its mode's place there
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
    ports = json.load(open(a.board or os.path.join(paths.OVS, "boards/swgt024_v2_0_unmanaged.json")))["ports"]	# rtlsim's default
    cages = {p["sfp"]["slot"]: (p["phys"], p["front"]) for p in ports if "sfp" in p}
    if not cages:
        print("test_sfp_port: SKIPPED (this board has no cage)")
        return 0
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim)

    def links():
        """{slot: what the firmware says of its port: the link's speed, or "down"}"""
        v, got = fw.read("stat"), {}
        for s, (_, front) in cages.items():
            link = v.get(f"state.port.{front}.link")
            got[s] = v.get(f"state.port.{front}.speed") if link == "up" else link
        return got

    def after(ms, *lines):
        """links(), after these lines and that time"""
        for line in lines:
            fw.send(line)
        b.advance(b.now + ms * 1000)
        return links()

    def speed(s, how):
        """links(), after a cage's speed was set: by the cage's number, or by its port's, as RTLPlayground's own firmware has it"""
        try:
            fw.config(f"sfp {s} {how}")
        except fwcli.Refused:
            fw.config(f"sfp {cages[s][1]} {how}")
        return after(3000)

    def modes():
        return int(re.search(r"VAL: 0x([0-9a-f]{8})", fw.send(f"regget {SDS_MODES}"))[1], 16)
    try:
        b.wait_uart(PROMPT, 30_000_000)
        b.advance(b.now + 10_000)
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 3_000_000)[1], a.board)
        for phys, _ in cages.values():
            b.link(phys, True, "10g")
        none = dict.fromkeys(cages, "down")
        got = after(3000)
        check(got == none, f"a cable in every cage, and no module: no link {got}, SDS_MODES {modes():#x}")
        for s, (phys, front) in sorted(cages.items()):
            up, off = {**none, s: "10g"}, OFF << SHIFT[phys]
            was_off = modes() & off == off
            b.pending()		# what was printed until now
            b.sfp(s, mksfp.eeprom("10g"))
            b.advance(b.now + 3_000_000)
            said, got = b.pending(), links()
            order = [m[0] for m in re.finditer(r"Module: RTLSIM|<new link: ", said)]
            check(got == up and "<new link: " in order and order[0] == "Module: RTLSIM",
                  f"cage {s}, front port {front}, its SerDes {'off' if was_off else 'on'} while empty; a module: its port has a link, after the firmware "
                  f"has read the module {got, order}")
            was = modes()
            got = after(500, f"regset {SDS_MODES} {was | off:08x}"), after(500, f"regset {SDS_MODES} {was:08x}")
            check(was & off != off and got == (none, up), f"its SerDes off: no link; on again, in mode {(was & off) >> SHIFT[phys]:#x}: a link {got}")
            got = {}
            for sp in SPEEDS:
                b.link(phys, True, "10g")
                here = speed(s, sp)[s]
                b.link(phys, True, sp)
                got[sp] = here, after(1000)[s]
            b.link(phys, True, "10g")
            back = speed(s, "auto")
            check(got == {sp: ("10g" if sp == "10g" else "down", sp) for sp in SPEEDS} and back == up and modes() == was,
                  f"its speed set, with 10G at the other end, and with the same there {got}; back to auto {back}, SDS_MODES as before {modes() == was}")
            b.sfp(s, None)
            got = after(3000)
            check(got == none, f"the module pulled: no link {got}, SDS_MODES {modes():#x}")
            b.link(phys)
            got = {}
            for sp in SPEEDS:
                b.sfp(s, mksfp.eeprom(sp))
                got[sp] = after(3000)
                b.sfp(s, None)
                b.advance(b.now + 1_000_000)
            check(got == {sp: {**none, s: sp} for sp in SPEEDS}, f"a module for each speed, and the same at the other end: a link at that speed {got}")
            b.link(phys, True, "10g")
        said = fw.send(f"sfp {front} 5g")
        if "Usage" in said:
            check(re.search(r"\bsfp \[", said) and all(x in said for x in (*SPEEDS, "auto")),
                  f"a speed that there isn't: the answer says how sfp goes, with every speed that it takes {said!r}")
    finally:
        b.close()
    print("test_sfp_port: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

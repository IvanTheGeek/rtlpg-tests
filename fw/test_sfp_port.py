#!/usr/bin/env python3
"""test_sfp_port.py - an SFP cage's port has a link once the firmware has set its module up, in rtlsim --control.

    fw/test_sfp_port.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The chip reaches a module by a SerDes, and the firmware gives that the mode for
the module (SDS_MODES, 0x7b20; 0x1f is off). There is a cable in every cage from
the start. For each cage in turn:
- empty, its port has no link: some firmwares leave the SerDes on then;
- a module in it: the port gets its link, and if its SerDes was off, that is
  once the firmware has read the module: the console has the module's name first;
- the SerDes switched off by its register, as by a build that forgets it, or
  one for another board: the firmware sees the link go, and come back with
  the mode;
- the port's speed set, and back to auto: a link after each;
- the module pulled: no link.
The other cage's port stays as it is meanwhile.

An image for another revision of a board, whose cages are wired otherwise,
never finds the modules, and fails here: their SerDes stay off.
"""
import argparse, json, os, re, subprocess, sys, tempfile
from test_port_status import Bench, PROMPT, fwcli, paths

SDS_MODES, OFF = "7b20", 0x1f
SHIFT = {3: 0, 8: 5}		# physical port: its mode's place there
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def module():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "sfp.bin")
        subprocess.run([sys.executable, os.path.join(paths.OVS, "tools/mksfp.py"), path], check=True)
        with open(path, "rb") as f:
            return f.read()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    ports = json.load(open(a.board or os.path.join(paths.OVS, "boards/swgt024_v2_0_unmanaged.json")))["ports"]	# rtlsim's default
    cages = {p["sfp"]["slot"]: (p["phys"], p["front"]) for p in ports if "sfp" in p}
    eeprom = module()
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim)

    def links():
        """{slot: what the firmware says of its port's link}"""
        v = fw.read("stat")
        return {s: v.get(f"state.port.{front}.link") for s, (_, front) in cages.items()}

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
            up, off = {**none, s: "up"}, OFF << SHIFT[phys]
            was_off = modes() & off == off
            b.pending()		# what was printed until now
            b.sfp(s, eeprom)
            b.advance(b.now + 3_000_000)
            said, got = b.pending(), links()
            order = [m[0] for m in re.finditer(r"Module: RTLSIM|<new link: ", said)]
            check(got == up and "<new link: " in order and (not was_off or order[0] == "Module: RTLSIM"),
                  f"cage {s}, front port {front}, its SerDes {'off' if was_off else 'on'} while empty; a module: its port has a link"
                  f"{', after the firmware has read the module' if was_off else ''} {got, order}")
            was = modes()
            got = after(500, f"regset {SDS_MODES} {was | off:08x}"), after(500, f"regset {SDS_MODES} {was:08x}")
            check(was & off != off and got == (none, up), f"its SerDes off: no link; on again, in mode {(was & off) >> SHIFT[phys]:#x}: a link {got}")
            got = speed(s, "2g5"), speed(s, "auto")
            check(got == (up, up) and modes() == was, f"its speed set to 2.5G, and back to auto: a link {got}, SDS_MODES as before {modes() == was}")
            b.sfp(s, None)
            got = after(3000)
            check(got == none, f"the module pulled: no link {got}, SDS_MODES {modes():#x}")
    finally:
        b.close()
    print("test_sfp_port: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

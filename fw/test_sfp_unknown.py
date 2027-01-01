#!/usr/bin/env python3
"""test_sfp_unknown.py - a module whose speed the firmware can't place leaves the other ports alone, in rtlsim --control.

    fw/test_sfp_unknown.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

A module says how fast it is, and the firmware gives the SerDes of its cage the
mode for that. It has none for some speeds: those of Fibre Channel, or of a
module that doesn't say. The modes of both SerDes are in one register
(SDS_MODES, 0x7b20), and what goes in there for such a module has to stay within
the bits of its own cage. A 25G module in one cage of a real switch once
switched the other one off, too (RTLPlayground's #668).
For each cage in turn, with a cable in every cage, and a 10G module in the other:
- a module of each speed in RATES goes in, and out again: the other cage's port
  keeps its link, and the other SerDes its bits. On a board with an RTL8224,
  that is the SerDes by which the chip reaches it, for four of the copper ports;
- with one of them in, the speed set to 10G by hand: both ports have a link;
- a 10G module after them: again both.
"""
import argparse, json, os, re, subprocess, sys, tempfile
from test_port_status import Bench, PROMPT, fwcli, paths

SDS_MODES = "7b20"
OWN = {3: 0x00207c1f, 8: 0x005f03e0}	# physical port: what is its SerDes's there: the mode, USXGMII's sub mode, a bit for an RTL8221B
RATES = 0x00, 0x15, 0x2b, 0x55		# as a module says it, in 100 MBd: not said, Fibre Channel at 2, 4 and 8 Gb/s
READ = r"Module: RTLSIM|unknown rate"	# once the firmware has read a module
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


def rated(eeprom, rate):
    """That module, but for its speed"""
    e = bytearray(eeprom)
    e[12] = rate
    e[63] = sum(e[:63]) & 0xff		# the checksum over these
    return bytes(e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    ports = json.load(open(a.board or os.path.join(paths.OVS, "boards/swgt024_v2_0_unmanaged.json")))["ports"]	# rtlsim's default
    cages = {p["sfp"]["slot"]: (p["phys"], p["front"]) for p in ports if "sfp" in p}
    if not cages:
        print("test_sfp_unknown: SKIPPED (this board has no cage)")
        return 0
    ten_g = module()
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim)

    def links():
        """The slots whose port has a link, as the firmware says"""
        v = fw.read("stat")
        return [s for s, (_, front) in sorted(cages.items()) if v.get(f"state.port.{front}.link") == "up"]

    def modes():
        return int(re.search(r"VAL: 0x([0-9a-f]{8})", fw.send(f"regget {SDS_MODES}"))[1], 16)

    def plug(s, eeprom):
        """What the console says to that, and how it is then: links(), modes()"""
        b.pending()
        b.sfp(s, eeprom)
        b.advance(b.now + 5_000_000, lambda: re.search(READ if eeprom else "MODULE REMOVED", b.take_uart()))
        b.advance(b.now + 700_000)
        return b.pending(), links(), modes()

    def speed(s, how):
        """The cage's speed, by its own number, or by its port's, as RTLPlayground's own firmware has it"""
        try:
            said = "".join(fw.config(f"sfp {s} {how}"))
        except fwcli.Refused as e:
            said = str(e)
        if "not SFP port" in said:
            fw.config(f"sfp {cages[s][1]} {how}")
        b.advance(b.now + 3_000_000)
    try:
        b.wait_uart(PROMPT, 30_000_000)
        b.advance(b.now + 10_000)
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 3_000_000)[1], a.board)
        start, others = modes(), ~0		# before any module, and what is no cage's there
        for s, (phys, _) in cages.items():
            others &= ~OWN[phys]
            b.link(phys, True, "10g")
            plug(s, ten_g)
        for s, (phys, front) in sorted(cages.items()):
            _, before, was = plug(s, None)
            was = was & ~others | start & others
            unread, lost, bits = [], {}, {}
            for rate in RATES:
                said, up, now = plug(s, rated(ten_g, rate))
                _, up_after, now_after = plug(s, None)
                if not re.search(READ, said):
                    unread.append(hex(rate))
                if not set(before) <= set(up) or before != up_after:
                    lost[hex(rate)] = up, up_after
                if (now ^ was | now_after ^ was) & ~OWN[phys]:
                    bits[hex(rate)] = f"{now:#x}", f"{now_after:#x}"
                    fw.send(f"regset {SDS_MODES} {was:08x}")		# for the next one
            check(not unread, f"cage {s}, front port {front}: the firmware reads a module of each of {len(RATES)} speeds; not read: {unread or 'none'}")
            check(before == [o for o in sorted(cages) if o != s] and not lost,
                  f"the other cages' ports with a link {before} keep it, with that module in, and once it is out; not so: {lost or 'none'}")
            check(not bits, f"SDS_MODES {was:#x} changes only for this cage; others' bits as well: {bits or 'none'}")
            plug(s, rated(ten_g, RATES[-1]))
            speed(s, "10g")
            by_hand = links()
            speed(s, "auto")
            plug(s, None)
            up = plug(s, ten_g)[1]
            check(by_hand == up == sorted(cages), f"its speed set to 10G by hand: a link {by_hand}; at auto, a 10G module: a link {up}")
    finally:
        b.close()
    print("test_sfp_unknown: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

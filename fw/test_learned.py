#!/usr/bin/env python3
"""test_learned.py - how many addresses the firmware says a port has learned, in rtlsim --control.

    fw/test_learned.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The chip counts them, and the firmware shows it for every port: state.port.N.macs
on an object-model image (which answers get port.1.pvid), stat's MACs before it.
Computers talk on the first two copper ports, and the counts have to be theirs,
and what the l2 table lists as learned, port by port:
- three on one port and two on the other; the switch's own address, which is
  static, counts nowhere;
- one of the two goes over to the first port;
- l2 forget: none, until one talks again.
"""
import argparse, collections, json, os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../oldnew"))
from bench import Bench, PROMPT
import fwcli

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
    one, two = ({"phys": p["phys"], "front": p["front"]} for p in [p for p in ports if "sfp" not in p][:2])
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim)
    try:
        b.wait_uart(PROMPT, 30_000_000)
        b.advance(b.now + 10_000)
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 3_000_000)[1] or "", a.board)

        def talk(port, *hosts):
            for h in hosts:
                b.sim.nic_inject(port["phys"], b"\xff" * 6 + b"\x02\0\0\0\0" + bytes((h,)) + b"\x88\xb5" + bytes(46))
            b.advance(b.now + 50_000)

        def same(on_one, on_two, msg):
            """The firmware shows these counts, and none for any other port; so does its table"""
            want = {p["front"]: n for p, n in ((one, on_one), (two, on_two)) if n}
            shown = {m[1]: int(v) for k, v in fw.read("stat").items() if (m := re.fullmatch(r"state\.port\.(\d+)\.macs", k))}
            table = collections.Counter(re.search(r"\bport (\w+)", v)[1] for v in fw.read("l2").values() if "static off" in v)
            check(len(shown) == len(ports) and {p: n for p, n in shown.items() if n} == want == table, f"{msg}: {shown}, the table has {dict(table)}")
        for p in (one, two):
            b.link(p["phys"], True, "1g")
        b.advance(b.now + 1_500_000)
        same(0, 0, "nobody has talked yet")
        talk(one, 1, 2, 3)
        talk(two, 4, 5)
        same(3, 2, "three on one port, two on the other")
        talk(one, 5)
        same(4, 1, "one of the two goes over to the first port")
        fw.config("l2 forget")
        same(0, 0, "l2 forget")
        talk(two, 4)
        same(0, 1, "one talks again")
    finally:
        b.close()
    print("test_learned: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

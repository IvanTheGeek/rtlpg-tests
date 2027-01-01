#!/usr/bin/env python3
"""test_flows.py - the flow sets the firmware's configurations compile to.

    fabric/test_flows.py IMAGE [--board BOARD] [--rtlsim build/rtlsim] [--update]

Each case boots IMAGE, runs CLI commands, ends the session and compares
rtlsim's --print-flows (fabric/compiler.h) with golden/CASE.flows (with
--board, golden/<board>/CASE.flows). No OVS. An object-model image (it
answers get port.1.pvid) takes each case's set/apply lines, an older one the
old commands; the two configure the same and compare with the same golden.
--update rewrites the golden files from this run; review the diff.

The flows depend on the chip, on which of its ports is which at the front, and
on the switch's MAC address. So a board without a golden of its own compares
with one that has the same chip and ports, whatever the MAC. If there is none,
nothing is checked, and the test says so.
"""
import argparse, difflib, json, os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "../fw"))
from console import Console, PROMPT

CASES = {                   # the old commands, the object model's
    "boot": ([], []),
    "vlans": (["vlan 10 2 3", "pvid 2 10", "pvid 3 10", "vlan 20 1t 3t"],
              ["set vlan.10.members 2-3", "set port.2.pvid 10", "set port.3.pvid 10",
               "set vlan.20.members 1,3", "set vlan.20.tagged 1,3", "apply"]),
    "isolate": (["isolate 1 3"], ["set port.1.isolate 3", "apply"]),
    "ingress": (["ingress 1t 2u"], ["set port.1.ingress tagged", "set port.2.ingress untagged", "apply"]),
    "igmp": (["igmp on"], ["set igmp.enabled on", "apply"]),
    "limits": (["storm 1 bcast 100 pps", "storm 1 umcast 1000 kbps", "storm 2 ucast 50 pps", "storm 2 mcast 200 pps",
                "bw in 1 1000", "bw in 2 2800", "bw in 2 drop", "bw out 3 0200", "lag 1 3 4"],
               ["set port.1.storm.bcast.rate 100", "set port.1.storm.bcast.unit pps", "set port.1.storm.umcast.rate 1000",
                "set port.1.storm.umcast.unit kbps", "set port.2.storm.ucast.rate 50", "set port.2.storm.ucast.unit pps",
                "set port.2.storm.mcast.rate 200", "set port.2.storm.mcast.unit pps", "set port.1.bw_in_kbps 4096",
                "set port.1.bw_in_mode fc", "set port.2.bw_in_kbps 10240", "set port.2.bw_in_mode drop",
                "set port.3.bw_out_kbps 512", "set lag.1.mode static", "set lag.1.members 3-4", "apply"]),
    "mirror": (["mirror 4 1 2 3r"], ["set mirror.port 4", "set mirror.rx 1-3", "set mirror.tx 1-2", "set mirror.enabled on", "apply"]),
}


def flows(rtlsim, image, board, case):
    c = Console(rtlsim, image, ["--print-flows"] + (["--board", board] if board else []))
    try:
        if not c.expect(PROMPT, 30):
            return None
        start = len(c.log)
        c.send("get port.1.pvid")
        if not c.expect(PROMPT, 10):
            return None
        for cmd in case[b"port.1.pvid " in c.log[start:]]:
            c.send(cmd)
            if not c.expect(PROMPT, 10):
                return None
        c.p.stdin.close()	# rtlsim finishes, prints the flows, ends
        c.expect(b"\x00", 30)
        c.p.wait(30)
        out = c.log.decode(errors="replace")
        return out[out.index("--- flows\n") + 10:] if "--- flows\n" in out else None
    finally:
        c.close()


def ports(path):
    """What the flows depend on in a board file; None without the file."""
    if not os.path.exists(path):
        return None
    b = json.load(open(path))
    return b["chip"], [(p["front"], p["phys"]) for p in b["ports"]]


def like(board):
    """The name of a board with a golden that has the same chip and ports as this file, and the folder; or None, None."""
    top, want = os.path.join(HERE, "golden"), ports(board)
    for name in ["swgt024_v2_0_unmanaged"] + sorted(d for d in os.listdir(top) if os.path.isdir(os.path.join(top, d))):
        if want and ports(os.path.join(paths.OVS, "boards", name + ".json")) == want:
            folder = os.path.join(top, name)
            return name, folder if os.path.isdir(folder) else top		# the first one's are in golden/ itself
    return None, None


def no_mac(flows):
    """Without the switch's own address, a locally administered one; no other in the flows starts like that."""
    return re.sub(r"\b06(:[0-9a-f]{2}){5}\b", "(its MAC)", flows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    ap.add_argument("--update", action="store_true")
    a = ap.parse_args()
    failures = 0
    gold, other = os.path.join(HERE, "golden", *([os.path.splitext(os.path.basename(a.board))[0]] if a.board else [])), None
    if not os.path.isdir(gold) and not a.update:
        other, gold = like(a.board)
        if not other:
            print("test_flows: skipped, no golden has this board's chip and ports; --update writes one")
            return 0
    for name, case in CASES.items():
        got = flows(a.rtlsim, a.image, a.board, case)
        cmds = case[0]
        path = os.path.join(gold, name + ".flows")
        if a.update and got is not None:
            os.makedirs(gold, exist_ok=True)
            open(path, "w").write(got)
        want = open(path).read() if os.path.exists(path) else ""
        if other and got:
            want, got = no_mac(want), no_mac(got)
        ok = got == want
        print(("PASS  " if ok else "FAIL  ") + f"{name}: {len(want.splitlines())} flows" + (f", as {other} has them" if other else "")
              + (f" ({'; '.join(cmds)})" if cmds else ""))
        if not ok:
            failures += 1
            sys.stdout.writelines(list(difflib.unified_diff(want.splitlines(True), (got or "(no flows)\n").splitlines(True),
                                                            "golden", "now", n=1))[:40])
    print(f"test_flows: {'ALL PASS' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

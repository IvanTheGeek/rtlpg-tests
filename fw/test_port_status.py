#!/usr/bin/env python3
"""test_port_status.py - what the firmware says of a copper port's link, in rtlsim --control.

    fw/test_port_status.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The firmware asks the port's PHY for its link (PHYSR, 0xa434 in MMD 31). With
a cable in front port 1, at each speed in turn, it should say:
- on the console, that the link is full duplex: state.port.1.duplex on an
  object-model image (which answers get port.1.pvid), port 1 show before it,
  with the speed as the PHY has it;
- to the neighbour, by LLDP, what kind of link it is: the MAU type in the
  802.3 MAC/PHY TLV. It has none for more than 1 Gb/s.
Without a cable port 1 show has the link down.
"""
import argparse, json, os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../oldnew"))
from bench import Bench, PROMPT
import fwcli

# rtlsim's name for the speed (and state.port.N.speed's): port N show's, and the MAU type
SPEEDS = {"10m": ("10M", 11), "100m": ("100M", 16), "1g": ("1000M", 30), "2g5": ("2500M", 0)}
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def shown(fw):
    """Front port 1's speed and duplex, on the console"""
    if fw.om:
        v = fw.get("state.port.1.speed state.port.1.duplex")
        return v.get("state.port.1.speed"), v.get("state.port.1.duplex")
    m = re.search(r"Link speed: (\w+)(?: (\w+) duplex)?", fw.send("port 1 show"))
    return m.groups() if m else None


def mau_type(b, phys):
    """In the next LLDP frame out of that port"""
    n, end = len(b.kept), b.now + 60_000_000
    while b.now < end:
        b.advance(b.now + 250_000)
        for port, _, f in b.kept[n:]:
            if port == phys:
                i = f.find(b"\x00\x12\x0f\x01")		# IEEE 802.3's, subtype 1: autonegotiation, abilities, MAU type
                return int.from_bytes(f[i + 7:i + 9], "big") if i > 0 else "no such TLV"
    return "no frame"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    ports = json.load(open(a.board or os.path.join(paths.OVS, "boards/swgt024_v2_0_unmanaged.json")))["ports"]	# rtlsim's default
    phys = next(p["phys"] for p in ports if p["front"] == "1")
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim)
    try:
        b.wait_uart(PROMPT, 30_000_000)
        b.advance(b.now + 10_000)
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 3_000_000)[1] or "", a.board)
        if not fw.om:
            got = shown(fw)
            check(got == ("Down", None), f"no cable: port 1 show has the link down {got}")
        fw.config("lldp on")
        for speed, (word, mau) in SPEEDS.items():
            b.link(phys, True, speed)
            b.advance(b.now + 1_500_000)
            got = shown(fw), mau_type(b, phys)
            check(got == ((speed if fw.om else word, "full"), mau),
                  f"{speed}: full duplex on the console, and by LLDP MAU type {mau} {got}")
    finally:
        b.close()
    print("test_port_status: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

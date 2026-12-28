#!/usr/bin/env python3
"""test_port_speed.py - what a port's speed and duplex setting does to its link, in rtlsim --control.

    fw/test_port_speed.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

A copper port links at the best that both ends of its cable offer, and the
setting says what the port offers. For front port 1 the firmware should say so
on the console, with what the other end offers, and at half duplex to the
neighbour, too: LLDP's MAU type, which test_port_status.py checks at full.
- the other end does up to 2.5G: each speed, 10M and 100M at each duplex;
- the port set to 2.5G and an other end that has 1G: no link;
- an other end that has half duplex only, as a hub: 100M half;
- a port switched off, and one in a cable test: no link, and after that as
  before.
"""
import argparse, json, os, re, sys
from test_port_status import Bench, PROMPT, fwcli, mau_type, paths

TO_100M = "10h,10f,100h,100f"
TO_1G, TO_2G5 = TO_100M + ",1000f", TO_100M + ",1000f,2g5"
# the older firmware's words, by the newer one's
SPEEDS = {"10M": "10m", "100M": "100m", "1000M": "1g", "2500M": "2g5"}
OFFERS = {"10Base-Half": "10h", "10Base-Full": "10f", "100Base-Half": "100h", "100Base-Full": "100f", "1000Base-Full": "1000f",
          "2500Base-Full": "2g5"}
SETTINGS = (	# what follows port 1, the link, the other end's offer as the port hears it, the MAU type
    ("100m half", "100m half", TO_100M, 15), ("100m full", "100m full", TO_100M, None), ("100m", "100m full", TO_100M, None),
    ("10m half", "10m half", TO_100M, 10), ("10m full", "10m full", TO_100M, None), ("10m", "10m full", TO_100M, None),
    ("1g", "1g full", TO_2G5, None), ("2g5", "2g5 full", TO_2G5, None), ("auto", "2g5 full", TO_2G5, None))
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
    phys = next(p["phys"] for p in ports if p["front"] == "1")
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim)

    def shown(ms=1500):
        """Front port 1's link, and the other end's offer, after that time: ("100m half", "10h,100h"), ("down", "") without one"""
        b.advance(b.now + ms * 1000)
        if fw.om:
            v = fw.get("state.port.1.link state.port.1.speed state.port.1.duplex state.port.1.lp_adv")
            v = {k.rsplit(".", 1)[1]: x for k, x in v.items()}
            others = v.get("lp_adv", "").replace("none", "")
            return (f"{v['speed']} {v['duplex']}" if v.get("link") == "up" else "down"), others
        text = fw.send("port 1 show")
        m = re.search(r"Link speed: (\w+)(?: (\w+) duplex)?", text)
        others = re.search(r"Link Partner advertises:(.*)", text)
        return (f"{SPEEDS.get(m[1], m[1])} {m[2]}" if m[2] else m[1].lower()), ",".join(OFFERS.get(w, w) for w in others[1].split())
    try:
        b.wait_uart(PROMPT, 30_000_000)
        b.advance(b.now + 10_000)
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 3_000_000)[1] or "", a.board)
        got = shown()
        check(got == ("down", ""), f"no cable: no link, and nothing of an other end {got}")
        b.link(phys, True, "2g5")
        got = shown()
        check(got == ("2g5 full", TO_2G5), f"an other end up to 2.5G, the port as the firmware starts it {got}")
        fw.config("lldp on")
        for setting, link, others, mau in SETTINGS:
            fw.config(f"port 1 {setting}")
            got = shown(), mau and mau_type(b, phys)
            check(got == ((link, others), mau), f"port 1 {setting}: {link}{f', and by LLDP MAU type {mau}' if mau else ''} {got}")
        b.link(phys, True, "1g")
        got = [shown()]
        fw.config("port 1 2g5")
        got.append(shown())
        fw.config("port 1 auto")
        got.append(shown())
        check(got == [("1g full", TO_1G), ("down", ""), ("1g full", TO_1G)], f"an other end up to 1G: no link while the port is set to 2.5G {got}")
        b.link(phys, True, "100m-half")
        got = shown(), mau_type(b, phys)
        check(got == (("100m half", "10h,100h"), 15), f"a hub: 100M half, and by LLDP MAU type 15 {got}")
        fw.config("port 1 off")
        got = [shown()]
        fw.config("port 1 on")
        got.append(shown())
        check(got == [("down", ""), ("100m half", "10h,100h")], f"off, and on again {got}")
        fw.send("do port.1.cabletest" if fw.om else "port 1 cabletest")
        got = [shown(500)[0]]
        for _ in range(10):		# 1 s of silence, then the test, which the firmware gives up after 5 s without an answer
            got.append(shown(1000)[0])
        ended = got.index("100m half") if "100m half" in got else 0
        check(ended > 1 and got == ["down"] * ended + ["100m half"] * (11 - ended), f"a cable test: no link until it ends {got}")
    finally:
        b.close()
    print("test_port_speed: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

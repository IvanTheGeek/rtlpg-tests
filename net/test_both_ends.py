#!/usr/bin/env python3
"""test_both_ends.py - two switches on one cable link at the best that both of them are set to.

    net/test_both_ends.py IMAGE [--rtlsim build/rtlsim]

Switches a, b and c in a row (tools/rtlswitch.py Net): a copper cable between the
front ports 4 of a and b, and one between the cages that b and c have at port 5,
with modules for 10G. Hosts h1 on a.1 and h3 on c.1.
- As the firmwares start them, they link at 2.5G and at 10G, and h1 reaches h3.
- a's port set to each speed and duplex: b's, which nobody has touched, says the
  same, and has a's offer as its link partner's; h1 reaches h3 at each. Set to
  100M or less, a hears b's offer up to 100M, as fw/test_port_speed.py has it.
  Switched off, it is down at both ends, and back once it is on.
- a's at 100M and b's at 1G: no link at either end, and nothing passes, nor once
  the cable has been pulled and is back in. With b's at auto they link at 100M.
- b's cage set to 1G, which its module for 10G does, too: no link at either end,
  and one at 1G once c's is set to that as well. Both back to auto: 10G again.
Needs sudo; skipped without it.
"""
import argparse, os, re, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
import fwcli
from console import PROMPT
from waits import becomes, settled, until

failures = 0
IP = {"a": "192.168.2.2", "b": "192.168.2.3", "c": "192.168.2.4", "h1": "192.168.2.11", "h3": "192.168.2.13"}
UP_TO_100M = "10h,10f,100h,100f"
ALL = UP_TO_100M + ",1000f,2g5"
SETTINGS = (("100m half", "100m half", "100h"), ("100m full", "100m full", "100f"), ("100m", "100m full", "100h,100f"), ("10m half", "10m half", "10h"),
            ("10m", "10m full", "10h,10f"), ("1g", "1g full", "1000f"), ("2g5", "2g5 full", "2g5"), ("auto", "2g5 full", ALL))		# a's, the link, a's offer
# the older firmware's words, by the newer one's
SPEEDS = {"10M": "10m", "100M": "100m", "1000M": "1g", "2500M": "2g5"}
OFFERS = {"10Base-Half": "10h", "10Base-Full": "10f", "100Base-Half": "100h", "100Base-Full": "100f", "1000Base-Full": "1000f", "2500Base-Full": "2g5"}


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("both_ends: no passwordless sudo, skipped")
        return 0
    ten = {"args": ["--link", "8=10g"]}		# a module for 10G in the first cage
    net = Net(a.image, {"switches": {"a": {}, "b": ten, "c": ten}, "links": [["a.4", "b.4"], ["b.5", "c.5"]],
                        "hosts": {"h1": {"port": "a.1", "ip": IP["h1"] + "/24"}, "h3": {"port": "c.1", "ip": IP["h3"] + "/24"}}},
              a.rtlsim, prefix=f"e{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
    fw = {}

    def addresses(net):
        for sw in "abc":
            fw[sw] = fwcli.FwCli(fwcli.console_sender(net.labs[sw].console))
            fw[sw].config(f"ip {IP[sw]}")

    def reaches():
        return net.sh("h1", "ping", "-c", "2", "-i", "0.2", "-W", "1", IP["h3"]).returncode == 0

    def copper(sw):
        """What the firmware says of its port 4's link, and of what the other end offers: ("100m half", "10h,100h"), or "down" and ""."""
        if fw[sw].om:
            v = {k.rsplit(".", 1)[1]: x for k, x in fw[sw].get("state.port.4.link state.port.4.speed state.port.4.duplex state.port.4.lp_adv").items()}
            return f"{v['speed']} {v['duplex']}" if v.get("link") == "up" else "down", v.get("lp_adv", "").replace("none", "")
        text = fw[sw].send("port 4 show")
        m, others = re.search(r"Link speed: (\w+)(?: (\w+) duplex)?", text), re.search(r"Link Partner advertises:(.*)", text)
        return (f"{SPEEDS.get(m[1], m[1])} {m[2]}" if m[2] else m[1].lower()), ",".join(OFFERS.get(w, w) for w in others[1].split())

    def both(read, want):
        """What both ends say, once it is what's wanted, or what they said last"""
        return becomes(lambda: [read(sw) for sw in want], list(want.values()))

    def cage(sw):
        v = fw[sw].read("stat")
        return v.get("state.port.5.speed") if v.get("state.port.5.link") == "up" else "down"

    def sfp(sw, how):
        """The cage's speed: by the cage's number, or by the port's, as RTLPlayground's own firmware has it"""
        try:
            fw[sw].config(f"sfp 1 {how}")
        except fwcli.Refused:
            fw[sw].config(f"sfp 5 {how}")
    try:
        net.start(ready=PROMPT, after_boot=addresses)
        got = both(copper, {"a": ("2g5 full", ALL), "b": ("2g5 full", ALL)}), both(cage, {"b": "10g", "c": "10g"})
        for h, sw in ("h1", "a"), ("h3", "c"):
            settled(net.labs[sw], net.host_ns(h), IP[sw])
        check(got == ([("2g5 full", ALL)] * 2, ["10g"] * 2) and until(reaches), f"as they start: 2.5G on copper, 10G from cage to cage, and h1 reaches h3 {got}")

        for setting, link, offer in SETTINGS:
            fw["a"].config(f"port 4 {setting}")
            want = {"a": (link, ALL if "g" in link else UP_TO_100M), "b": (link, offer)}
            got = both(copper, want)
            check(got == list(want.values()) and until(reaches), f"a's port 4 {setting}: {link} at both, b hears of {offer}, and h1 reaches h3 {got}")
        down = {"a": ("down", ""), "b": ("down", "")}
        fw["a"].config("port 4 off")
        got = both(copper, down), reaches()
        fw["a"].config("port 4 on")
        got = *got, both(copper, want), until(reaches)
        check(got == (list(down.values()), False, list(want.values()), True), f"a's port 4 off: down at both, h1 doesn't reach h3; and on: as before {got}")

        fw["a"].config("port 4 100m")
        fw["b"].config("port 4 1g")
        got = both(copper, down), reaches()
        check(got == (list(down.values()), False), f"a's at 100M, b's at 1G: no link at either, and h1 doesn't reach h3 {got}")
        net.link("a.4", False)
        net.link("a.4", True)
        got = both(copper, down), reaches()
        want = {"a": ("100m full", UP_TO_100M), "b": ("100m full", "100h,100f")}
        fw["b"].config("port 4 auto")
        got = *got, both(copper, want), until(reaches)
        check(got == (list(down.values()), False, list(want.values()), True), f"the cable pulled and back in: the same. Then b's at auto: 100M at both, and h1 reaches h3 {got}")

        sfp("b", "1g")
        got = both(cage, {"b": "down", "c": "down"}), reaches()
        check(got == (["down"] * 2, False), f"b's cage at 1G, c's at 10G: no link at either, and h1 doesn't reach h3 {got}")
        sfp("c", "1g")
        got = both(cage, {"b": "1g", "c": "1g"}), until(reaches)
        check(got == (["1g"] * 2, True), f"c's at 1G, too: they link at that, with their modules for 10G, and h1 reaches h3 {got}")
        sfp("b", "auto")
        sfp("c", "auto")
        got = both(cage, {"b": "10g", "c": "10g"}), until(reaches)
        check(got == (["10g"] * 2, True), f"both back to auto: 10G again, and h1 reaches h3 {got}")
    finally:
        net.stop()
    print("test_both_ends: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

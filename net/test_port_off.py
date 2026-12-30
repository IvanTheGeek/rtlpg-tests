#!/usr/bin/env python3
"""test_port_off.py - a port switched off in the firmware is down, at both ends.

    net/test_port_off.py IMAGE [--rtlsim build/rtlsim]

Switches a and b (tools/rtlswitch.py Net), a cable between their front ports 4;
hosts h1 and h2 on a.1 and a.2, h3 on b.1. Configured only through the
firmware's CLI (lib/fwcli.py). Port 2 of a is switched off, then on:
- h2 loses the link, as if its cable was pulled, and the firmware says so;
- h1 doesn't reach it, and does again after.
The same with port 4 of a, for the switch at its other end: b's firmware sees
its port 4 go down and come back. A cable that was pulled at a's end while the
port was on stays pulled when it is switched off and on. And a port set to a
speed that the host on it doesn't have is down at both ends, too, until it is
set to one that it has.
Needs sudo; skipped without it.
"""
import argparse, os, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
import fwcli
from console import PROMPT
from waits import settled, until

failures = 0
IP = {"a": "192.168.2.2", "b": "192.168.2.3", "h1": "192.168.2.11", "h2": "192.168.2.12", "h3": "192.168.2.13"}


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
        print("port_off: no passwordless sudo, skipped")
        return 0
    net = Net(a.image, {"switches": {"a": {}, "b": {}}, "links": [["a.4", "b.4"]],
                        "hosts": {h: {"port": p, "ip": IP[h] + "/24"} for h, p in (("h1", "a.1"), ("h2", "a.2"), ("h3", "b.1"))}},
              a.rtlsim, prefix=f"o{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
    fw = {}

    def addresses(net):
        for sw in "ab":
            fw[sw] = fwcli.FwCli(fwcli.console_sender(net.labs[sw].console))
            fw[sw].config(f"ip {IP[sw]}")

    def reaches(host):
        return net.sh("h1", "ping", "-c", "2", "-i", "0.2", "-W", "1", IP[host]).returncode == 0

    def carrier(host):
        """Whether the host's port has a link: "1" or "0\""""
        return net.sh(host, "cat", "/sys/class/net/eth0/carrier").stdout.strip()

    def link(sw, port):
        """What the firmware says of a port's link"""
        return fw[sw].read("stat").get(f"state.port.{port}.link")
    try:
        net.start(ready=PROMPT, after_boot=addresses)
        for h, sw in ("h1", "a"), ("h2", "a"), ("h3", "b"):
            settled(net.labs[sw], net.host_ns(h), IP[sw])
        check(until(lambda: reaches("h2") and reaches("h3")), "h1 on a reaches h2 there and h3 on b")

        fw["a"].config("port 2 off")
        ok = until(lambda: carrier("h2") == "0")
        check(ok and carrier("h1") == "1", "a's port 2 off: h2 has no link, h1 still has one")
        check(until(lambda: link("a", 2) == "down") and link("a", 1) == "up", "a's firmware says so, too")
        check(not reaches("h2") and until(lambda: reaches("h3")), "h1 doesn't reach h2, but h3")
        fw["a"].config("port 2 auto")
        ok = until(lambda: carrier("h2") == "1" and link("a", 2) == "up")
        check(ok and until(lambda: reaches("h2")), "on again: h2 has its link back, a's firmware says so, and h1 reaches it")

        fw["a"].config("port 2 2g5")
        ok = until(lambda: carrier("h2") == "0" and link("a", 2) == "down")
        check(ok and carrier("h1") == "1" and not reaches("h2"), "a's port 2 set to 2.5G, and h2 does 1G: no link at either end")
        fw["a"].config("port 2 100m half")
        ok = until(lambda: carrier("h2") == "1" and link("a", 2) == "up")
        check(ok and until(lambda: reaches("h2")), "set to 100M half: h2 has its link back, a's firmware says so, and h1 reaches it")

        fw["a"].config("port 4 off")
        check(until(lambda: link("b", 4) == "down") and link("b", 1) == "up", "a's port 4 off: b sees its own port 4 go down")
        fw["a"].config("port 4 auto")
        check(until(lambda: link("b", 4) == "up") and until(lambda: reaches("h3")), "on again: b sees it back, and h1 reaches h3")

        net.link("a.4", False)
        until(lambda: link("a", 4) == link("b", 4) == "down")		# b may hear of it later than a
        fw["a"].config("port 4 off", "port 2 off")		# port 2 goes along, and shows when that is done
        until(lambda: carrier("h2") == "0" and link("a", 2) == "down")
        fw["a"].config("port 4 auto", "port 2 auto")
        ok = until(lambda: link("a", 2) == "up" and reaches("h2"))
        check(ok and link("a", 4) == link("b", 4) == "down", "a cable pulled, the port switched off and on: still no link")
        net.link("a.4", True)
        check(until(lambda: link("a", 4) == link("b", 4) == "up") and until(lambda: reaches("h3")), "the cable back in: h1 reaches h3")
    finally:
        net.stop()
    print("test_port_off: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

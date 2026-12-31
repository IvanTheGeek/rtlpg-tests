#!/usr/bin/env python3
"""test_cages.py - a port in an SFP cage whose SerDes the firmware has off, or at another speed than the cable, is down, at both ends.

    net/test_cages.py IMAGE [--rtlsim build/rtlsim]

Switches a and b (tools/rtlswitch.py Net), a cable from cage to cage, their
front ports 5; hosts h1 on a.1, h2 on a.6, in a's other cage, and h3 on b.1.
- Once the firmwares have set the modules up, h1 reaches h2 and h3.
- a's SerDes for port 5 off, by its register, as a firmware leaves it that
  doesn't set it: b's port 5 has no link either, h1 doesn't reach h3, but h2.
  On an RTL8372, with a DAC between two of its cages, both ends went down, too.
- The one for port 6 off: h2 has no link, as if its cable was pulled.
- Each on again: all as before.
- a's port 5 set to 10G by the command sfp, while the cable is one for 1G, as
  the modules are: down at both ends, too, and back with auto.
Needs sudo; skipped without it.
"""
import argparse, os, re, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
import fwcli
from console import PROMPT
from waits import settled, until

SDS_MODES = "7b20"
OFF = {5: 0x1f << 5, 6: 0x1f}		# front port: its SerDes's mode there, off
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
        print("sfp_port: no passwordless sudo, skipped")
        return 0
    net = Net(a.image, {"switches": {"a": {}, "b": {}}, "links": [["a.5", "b.5"]],
                        "hosts": {h: {"port": p, "ip": IP[h] + "/24"} for h, p in (("h1", "a.1"), ("h2", "a.6"), ("h3", "b.1"))}},
              a.rtlsim, prefix=f"s{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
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

    def speed(how):
        """a's port 5 set to it: by the cage's number, or by the port's, as RTLPlayground's own firmware has it"""
        try:
            fw["a"].config(f"sfp 1 {how}")
        except fwcli.Refused:
            fw["a"].config(f"sfp 5 {how}")

    def serdes(port, off):
        """a's for that port, off or as the firmware set it"""
        fw["a"].send(f"regset {SDS_MODES} {was | OFF[port] if off else was:08x}")
    try:
        net.start(ready=PROMPT, after_boot=addresses)
        ok = until(lambda: link("a", 5) == link("b", 5) == link("a", 6) == "up")
        for h, sw in ("h1", "a"), ("h3", "b"):
            settled(net.labs[sw], net.host_ns(h), IP[sw])
        check(ok and until(lambda: carrier("h2") == "1" and reaches("h2") and reaches("h3")),
              "the modules are set up: h1 on a reaches h2 in a's other cage, and h3 on b, from cage to cage")
        was = int(re.search(r"VAL: 0x([0-9a-f]{8})", fw["a"].send(f"regget {SDS_MODES}"))[1], 16)

        serdes(5, off=True)
        ok = until(lambda: link("a", 5) == link("b", 5) == "down")
        check(ok and link("a", 6) == "up" and carrier("h2") == "1", "a's SerDes for port 5 off: a says that the port is down, and b of its own")
        check(not reaches("h3") and until(lambda: reaches("h2")), "h1 doesn't reach h3, but h2")
        serdes(5, off=False)
        ok = until(lambda: link("a", 5) == link("b", 5) == "up")
        check(ok and until(lambda: reaches("h3")), "on again: both have the link back, and h1 reaches h3")

        serdes(6, off=True)
        ok = until(lambda: carrier("h2") == "0" and link("a", 6) == "down")
        check(ok and carrier("h1") == "1" and link("a", 5) == "up" and not reaches("h2"), "the one for port 6 off: h2 has no link, h1 doesn't reach it")
        serdes(6, off=False)
        ok = until(lambda: carrier("h2") == "1" and link("a", 6) == "up")
        check(ok and until(lambda: reaches("h2")), "on again: h2 has its link back, and h1 reaches it")

        speed("10g")
        ok = until(lambda: link("a", 5) == link("b", 5) == "down")
        check(ok and not reaches("h3") and until(lambda: reaches("h2")),
              "a's port 5 set to 10G, and the cable is one for 1G: both ends say down, h1 doesn't reach h3, but h2")
        speed("auto")
        ok = until(lambda: link("a", 5) == link("b", 5) == "up")
        check(ok and until(lambda: reaches("h3")), "back to auto: both have the link back, and h1 reaches h3")
    finally:
        net.stop()
    print("test_cages: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

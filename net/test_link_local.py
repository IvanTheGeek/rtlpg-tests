#!/usr/bin/env python3
"""test_link_local.py - BPDUs, LLDP and LACP frames go no further than the switch.

    net/test_link_local.py IMAGE [--rtlsim build/rtlsim]

Linux hosts on front ports 1-3 of a switch on OVS (tools/rtlswitch.py),
configured only through the firmware's CLI (lib/fwcli.py). Host 1 is a
neighbouring switch: it sends the frames, host 2 listens for them. Checks:
- as after a boot, STP and LLDP off: their frames go on to host 2, as through
  an unmanaged switch; an LACP frame doesn't, the chip drops it from its reset;
- STP on: the firmware takes host 1 for the root, and host 2 gets none of
  host 1's BPDUs; also when port 1 takes tagged frames only, and when the
  BPDU has the tag of a VLAN that the switch doesn't have;
- LACP on front ports 3 and 4: the firmware hears its partner, host 3, while
  STP blocks port 3; host 2 doesn't get a frame of host 1's, nor once LACP is
  off again;
- LLDP on: host 2 doesn't get host 1's frame; off again, it does.
RTLPlayground's doc/stp.md, doc/l2.md and doc/lacp.md have the chip's side,
measured on a switch, the last more of it at its commit 5668618. Needs sudo;
skipped without it.
"""
import argparse, itertools, os, re, subprocess, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Lab
from console import PROMPT
import fwcli
from lacp_partner import ACT, AGG, TIMEOUT, info	# fwcli.py puts oldnew/ on the path

failures = 0
HOSTS = {"1": "192.168.2.11/24", "2": "192.168.2.12/24", "3": "192.168.2.13/24"}
FORWARDING = 0xf << 8		# MSTP_STATES 0x5310: front ports 1 and 2, physical 4 and 5 on the SWTG024AS
BLOCKING, PORT_3 = 1 << 12, 3 << 12	# the same for front port 3
GROUP = "0180c20000"
# in a host's namespace: a line in is a frame to send, a line out one that came for a link-local address
WIRE = """
import socket, sys, threading
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind(("eth0", 3))
def hear():
    while True:
        f, a = s.recvfrom(2048)
        if a[2] != socket.PACKET_OUTGOING and f.hex().startswith("%s"):
            print(f.hex(), flush=True)
threading.Thread(target=hear, daemon=True).start()
print("ready", flush=True)
for line in sys.stdin:
    s.send(bytes.fromhex(line))
""" % GROUP


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def until(cond, timeout):
    end = time.time() + timeout
    while not cond():
        if time.time() > end:
            return False
        time.sleep(0.1)
    return True


class Host:
    macs = itertools.count(1)

    def __init__(self, lab, front):
        self.p = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", lab.host_ns(front), sys.executable, "-c", WIRE],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.p.stdout.readline()
        self.heard = ""
        threading.Thread(target=self.hear, daemon=True).start()

    def hear(self):
        for line in self.p.stdout:
            self.heard += line

    def send(self, last, rest):
        """A frame to the group's address, from a MAC of its own, which it returns."""
        mac = f"02eeee0000{next(self.macs):02x}"
        self.p.stdin.write((GROUP + last + mac + rest).ljust(120, "0") + "\n")
        self.p.stdin.flush()
        return mac


def bpdu(root, tag="", cost=0, bridge=None):
    """What an RSTP bridge sends that is the root, or `cost` away from it, a proposal: its LLC frame, length first."""
    b = "424203" + "0000" "02" "02" "3e" + root + f"{cost:08x}" + (bridge or root) + "8001" "0000" "1400" "0200" "0f00" "00"
    return f"{tag}{len(b) // 2:04x}{b}"


LLDP = "88cc" "0207" "0402eeeeeeeeee" "0402" "0731" "0602" "0078" "0000"
LACP = "8809" "0101" "0114" + info(0x8000, bytes.fromhex("02eeeeeeeeee"), 42, 0x8000, 1, ACT | AGG | TIMEOUT).hex() \
    + "0214" + info(0, bytes(6), 0, 0, 0, 0).hex() + "0310" + "00" * 66


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("link_local: no passwordless sudo, skipped")
        return 0
    lab = Lab(a.image, name=f"k{os.getpid() % 100000}", hosts=HOSTS, rtlsim=a.rtlsim, console=True, stderr=open(os.devnull, "w"))
    hosts = {}

    def goes_on(last, rest):
        """Host 1 sends the frame: does host 2 get it, once, within a second?"""
        mac = hosts["1"].send(last, rest)
        until(lambda: mac in hosts["2"].heard, 1)
        return hosts["2"].heard.count(mac) == 1

    def config(*old):
        fw.config(*old)
        time.sleep(0.5)		# until OVS has the flows

    def root(mac, tag=""):
        """Host 1 is a root bridge, a BPDU a second, until the firmware has it as the root and both ports forward."""
        def there():
            hosts["1"].send("00", bpdu("0000" + mac, tag))
            time.sleep(1)
            v = fw.read("stp status")
            return (v.get("state.stp.root_port") == "1" and mac in v.get("state.stp.root", "").replace(":", "")
                    and states() & FORWARDING == FORWARDING)
        return until(there, 20)

    def states():
        m = re.search(r"VAL: 0x([0-9a-f]+)", fw.cmd("regget 5310"))
        return int(m.group(1), 16) if m else 0

    def blocked():
        """Host 3 is a bridge nearer to the root than the switch is: STP blocks port 3."""
        hosts["1"].send("00", bpdu("000002eeeeee0000"))
        hosts["3"].send("00", bpdu("000002eeeeee0000", cost=10, bridge="100002eeeeee0003"))
        time.sleep(1)
        return states() & PORT_3 == BLOCKING

    def lacp_heard():
        """It is an LACP partner as well."""
        hosts["3"].send("02", LACP)
        return blocked() and fw.read("lacp show").get("state.lacp.port.3.partner_sys", "").replace(":", "") == "02eeeeeeeeee"

    try:
        lab.start(attach=False)
        check(lab.console.expect(PROMPT, 30), "boots to the prompt")
        fw = fwcli.FwCli(fwcli.console_sender(lab.console))
        lab.attach()
        hosts.update((f, Host(lab, f)) for f in HOSTS)
        time.sleep(1)
        check(goes_on("00", bpdu("000002eeeeee0002")) and goes_on("0e", LLDP), "STP and LLDP off: host 1's BPDU and LLDP frame go on to host 2")
        check(not goes_on("02", LACP), "LACP never on: its LACP frame doesn't")

        config("stp on")
        check(root("02eeeeee0002"), "STP on: the firmware takes host 1 for the root")
        check(not goes_on("00", bpdu("000002eeeeee0002")), "and its BPDU doesn't go on to host 2")
        check(root("02eeeeee0001", "81000063"), "a BPDU tagged for VLAN 99, which isn't there: the firmware takes the better root")
        config("ingress 1t")
        check(root("02eeeeee0000"), "port 1 for tagged frames only: and a better one still")
        config("ingress 1a")
        check(until(blocked, 15), "host 3 is nearer to the root: STP blocks port 3")
        config("lag 1 lacp 3 4")
        check(until(lacp_heard, 5), "LACP on ports 3 and 4: the firmware hears its partner, host 3, on the blocked port 3")
        check(not goes_on("02", LACP), "and host 1's LACP frame doesn't go on to host 2")
        config("lag 1 lacp off", "stp off")
        check(not goes_on("02", LACP), "LACP off again: nor does it now")

        config("lldp on")
        check(not goes_on("0e", LLDP), "LLDP on: host 1's LLDP frame doesn't go on to host 2")
        config("lldp off")
        check(goes_on("0e", LLDP), "LLDP off again: it does")
    finally:
        for h in hosts.values():
            h.p.stdin.close()	# its loop ends
        lab.stop()
    print("test_link_local: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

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
That a frame doesn't come is certain once a later one has.
Whether the switch traps such a frame or drops it, it learns who sent it, as an
RTL8372 does: the firmware's l2 command has the sender on port 1, but not one on
the blocked port 3; what host 2 sends to it goes to port 1 alone; and it stays
known as long as it sends, though it sends nothing else.
RTLPlayground's doc/stp.md, doc/l2.md and doc/lacp.md have the rest of the
chip's side, measured on a switch, the last more of it at its commit 5668618.
Needs sudo; skipped without it.
"""
import argparse, itertools, os, re, subprocess, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Lab
from console import PROMPT
import fwcli
from waits import settled, until
from lacp_partner import ACT, AGG, TIMEOUT, info	# fwcli.py puts oldnew/ on the path

failures = 0
SW_IP, HOSTS = "192.168.2.2", {"1": "192.168.2.11/24", "2": "192.168.2.12/24", "3": "192.168.2.13/24"}
FORWARDING = 0xf << 8		# MSTP_STATES 0x5310: front ports 1 and 2, physical 4 and 5 on the SWTG024AS
BLOCKING, PORT_3 = 1 << 12, 3 << 12	# the same for front port 3
GROUP, SENDER = "0180c20000", "02eeee0000"
AGEING = 20		# s: long enough that none goes while the l2 list is read. The older firmware's never ends if the first one does
# in a host's namespace: a line in is a frame to send, a line out one that came for a link-local address or for one that sends to such
WIRE = """
import socket, sys, threading
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind(("eth0", 3))
def hear():
    while True:
        f, a = s.recvfrom(2048)
        if a[2] != socket.PACKET_OUTGOING and f.hex().startswith(%r):
            print(f.hex(), flush=True)
threading.Thread(target=hear, daemon=True).start()
print("ready", flush=True)
for line in sys.stdin:
    s.send(bytes.fromhex(line))
""" % ((GROUP, SENDER),)


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


class Host:
    macs = itertools.count(1)

    def __init__(self, lab, front):
        self.p = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", lab.host_ns(front), sys.executable, "-c", WIRE],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.p.stdout.readline()
        self.heard, self.sent = "", []		# what came, and the MACs that it sent from
        threading.Thread(target=self.hear, daemon=True).start()

    def hear(self):
        for line in self.p.stdout:
            self.heard += line

    def send(self, last, rest, mac=None, to=GROUP):
        """A frame to the group's address, or another, from a MAC of its own if none is given. Returns that."""
        mac = mac or f"{SENDER}{next(self.macs):02x}"
        self.p.stdin.write((to + last + mac + rest).ljust(120, "0") + "\n")
        self.p.stdin.flush()
        self.sent.append(mac)
        return mac


def colons(mac):
    return ":".join(re.findall("..", mac))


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
    trace = tempfile.NamedTemporaryFile("w")		# rtlsim's, of what the fabric learns
    lab = Lab(a.image, name=f"k{os.getpid() % 100000}", hosts=HOSTS, rtlsim=a.rtlsim, console=True, stderr=trace, extra=["--ageing", str(AGEING), "--trace-of"])
    hosts = {}

    def through(frm, *to):
        """All that this host has sent is where it goes: so is a frame for an address that nobody has, and then another"""
        for _ in range(2):
            mac = hosts[frm].send("fe", "88b5", to=SENDER)
            until(lambda: all(mac in hosts[h].heard for h in to))

    def goes_on(last, rest):
        """Host 1 sends the frame: does host 2 get it, once?"""
        mac = hosts["1"].send(last, rest)
        through("1", "2")
        return hosts["2"].heard.count(mac) == 1

    def in_force():
        """Open vSwitch has all settings. Host 2 asks: its port has none of its own"""
        settled(lab, lab.host_ns("2"), SW_IP)

    def config(*old):
        fw.config(*old)
        in_force()

    def port_of(*macs):
        """The ports on which the firmware's l2 has them, None where it doesn't"""
        l2 = {p.lower(): v for p, v in fw.read("l2").items()}
        found = [re.search(r"\bport (\d+)", l2.get(f"state.l2.{colons(m)}/1", "")) for m in macs]
        return [f and int(f[1]) for f in found]

    def known(mac):
        """The switch gets to know it, on port 1"""
        return until(lambda: port_of(mac) == [1])

    def learned(mac):
        """How many times the switch has learned it so far, on whatever port"""
        return open(trace.name).read().count("learned " + colons(mac))

    def goes_to(mac):
        """The other hosts that get a frame of host 2's for this address, which nobody has for its own"""
        me = hosts["2"].send(mac[-2:], "88b5", to=SENDER)
        through("2", "1", "3")
        return [h for h in ("1", "3") if mac + me in hosts[h].heard]

    def root(mac, tag=""):
        """Host 1 is a root bridge, a BPDU a second, until the firmware has it as the root and both ports forward. Then Open
        vSwitch does what it says."""
        def taken():
            hosts["1"].send("00", bpdu("0000" + mac, tag))
            time.sleep(1)
            v = fw.read("stp status")
            return v.get("state.stp.root_port") == "1" and mac in v.get("state.stp.root", "").replace(":", "")
        return until(taken) and until(lambda: taken() and states() & FORWARDING == FORWARDING, 180) and in_force() is None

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
        check(lab.console.expect(PROMPT, 60), "boots to the prompt")
        fw = fwcli.FwCli(fwcli.console_sender(lab.console))
        fw.config(f"ip {SW_IP}")
        lab.attach()
        for f in HOSTS:		# from now on it has a link
            settled(lab, lab.host_ns(f), SW_IP)
            hosts[f] = Host(lab, f)
        check(goes_on("00", bpdu("000002eeeeee0002")) and goes_on("0e", LLDP), "STP and LLDP off: host 1's BPDU and LLDP frame go on to host 2")
        check(not goes_on("02", LACP), "LACP never on: its LACP frame doesn't")
        got = [known(hosts["1"].send(*frame)) for frame in (("00", bpdu("000002eeeeee0002")), ("0e", LLDP), ("02", LACP))]
        check(got == [True] * 3, f"the switch knows who sent each of the three, on port 1 {got}")

        fw.config("stp on")
        check(root("02eeeeee0002"), "STP on: the firmware takes host 1 for the root")
        check(not goes_on("00", bpdu("000002eeeeee0002")), "and its BPDU doesn't go on to host 2")
        check(known(hosts["1"].send("00", bpdu("000002eeeeee0002"))), "but the switch knows who sent it, on port 1")
        check(root("02eeeeee0001", "81000063"), "a BPDU tagged for VLAN 99, which isn't there: the firmware takes the better root")
        config("ingress 1t")
        check(root("02eeeeee0000"), "port 1 for tagged frames only: and a better one still")
        config("ingress 1a")
        check(until(blocked), "host 3 is nearer to the root: STP blocks port 3")
        config("lag 1 lacp 3 4")
        check(until(lacp_heard), "LACP on ports 3 and 4: the firmware hears its partner, host 3, on the blocked port 3")
        last = hosts["3"].sent[-2:]
        after = [known(hosts["1"].send("02", LACP)) for _ in range(2)]
        got = port_of(*last), [learned(mac) for mac in last]
        check(after == [True] * 2 and got == ([None, None], [0, 0]), f"the switch hasn't learned who sent its last LACP frame and BPDU, but host 1's after them {after} {got}")
        check(not goes_on("02", LACP), "and host 1's LACP frame doesn't go on to host 2")
        config("lag 1 lacp off", "stp off")
        check(not goes_on("02", LACP), "LACP off again: nor does it now")

        config("lldp on")
        check(not goes_on("0e", LLDP), "LLDP on: host 1's LLDP frame doesn't go on to host 2")
        mac = hosts["1"].send("0e", LLDP)
        got = known(mac)
        in_force()		# the rule for it, too
        got = got, goes_to(mac), goes_to(SENDER + "ff")
        check(got == (True, ["1"], ["1", "3"]), f"what is for its sender goes to host 1 alone, what is for an address that nobody has to host 3 as well {got}")
        config("lldp off")
        check(goes_on("0e", LLDP), "LLDP off again: it does")

        start, mac, other = time.time(), hosts["1"].send("02", LACP), hosts["1"].send("02", LACP)
        both = known(mac) and known(other)
        while (took := time.time() - start) < 60:
            time.sleep(1)
            hosts["1"].send("02", LACP, mac)
            if took > AGEING + 2 and "aged out " + colons(other) in open(trace.name).read():
                break
        got = port_of(mac, other), learned(mac)
        check(both and got == ([1, None], 1), f"{took:.0f} s of an LACP frame a second: its sender is known, learned once, "
              f"and that of a single one forgotten, with an ageing time of {AGEING} s {got}")
    finally:
        for h in hosts.values():
            h.p.stdin.close()	# its loop ends
        lab.stop()
    print("test_link_local: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

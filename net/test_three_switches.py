#!/usr/bin/env python3
"""test_three_switches.py - three switches in a row, and spanning tree on.

    net/test_three_switches.py IMAGE [--rtlsim build/rtlsim]

Switches a, b and c (tools/rtlswitch.py Net), b in the middle: a cable between
the front ports 2 of a and b, one between the front ports 4 of b and c, and a
host on each switch's front port 1. The firmware sends its BPDUs from the
switch's own address with the port's number for the last digit. If the
addresses differed in that digit alone, the root's BPDUs would have the
address of the switch at the other end, with these ports whichever end is the
root. Then b would look for that switch at the root's cable, and nobody on b
could reach it.
Checks:
- the three addresses differ before the last digit;
- with c as the root, and then with a: all three have it as the root, and the
  cables' ends forward; its BPDUs come in on b with no other switch's address;
  after none of three of them does b have the switch at the other end at the
  root's cable (it may have it nowhere, as a change of the tree clears the
  table), and that one answers b's host each time; and each host reaches the
  other hosts and all three switches.
Needs sudo; skipped without it.
"""
import argparse, os, re, subprocess, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
import fwcli
from console import PROMPT, boot_mac

failures = 0
IP = {"a": "192.168.2.2", "b": "192.168.2.3", "c": "192.168.2.4",
      "h1": "192.168.2.11", "h2": "192.168.2.12", "h3": "192.168.2.13"}
CABLES = [["a.2", "b.2"], ["b.4", "c.4"]]
AT = {"a": "2", "c": "4"}		# b's front port for each end
PHYS = {"1": 4, "2": 5, "4": 7}		# front ports on the SWTG024AS
FORWARDING = 3				# in MSTP_STATES, 2 bits a port
# in a namespace: a line out for each BPDU that arrives at the interface, its sender
HEAR = """
import socket, sys, threading
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind((sys.argv[1], 3))
def hear():
    while True:
        f, a = s.recvfrom(2048)
        if a[2] != socket.PACKET_OUTGOING and f[:6].hex() == "0180c2000000":
            print(f[6:12].hex(":"), flush=True)
threading.Thread(target=hear, daemon=True).start()
print("ready", flush=True)
sys.stdin.read()
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def until(cond, timeout):
    end = time.time() + timeout
    while not (ok := cond()) and time.time() < end:
        time.sleep(0.05)
    return ok


class Ear:
    def __init__(self, ns, dev):
        self.p = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", ns, sys.executable, "-c", HEAR, dev],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.p.stdout.readline()
        self.heard = []
        threading.Thread(target=self.hear, daemon=True).start()

    def hear(self):
        for line in self.p.stdout:
            self.heard.append(line.strip())

    def stop(self):
        self.p.stdin.close()
        self.p.wait()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("three_switches: no passwordless sudo, skipped")
        return 0
    topo = {"switches": {"a": {}, "b": {}, "c": {}}, "links": CABLES,
            "hosts": {h: {"port": f"{sw}.1", "ip": IP[h] + "/24"} for h, sw in (("h1", "a"), ("h2", "b"), ("h3", "c"))}}
    net = Net(a.image, topo, a.rtlsim, prefix=f"r{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
    fw, ears = {}, {}

    def settings(net):		# before the cables carry anything
        for sw in "abc":
            fw[sw] = fwcli.FwCli(fwcli.console_sender(net.labs[sw].console))
            fw[sw].config(f"ip {IP[sw]}", "stp on")

    def ping(host, to):
        return net.sh(host, "ping", "-c", "1", "-W", "2", IP[to]).returncode == 0

    def tree(root):
        """What isn't yet as it should be with this root"""
        wrong = []
        for sw in "abc":
            has = fw[sw].read("stp status").get("state.stp.root", "")
            if not has.endswith(mac[root].replace(":", "")):
                wrong.append(f"{sw}'s root is {has}")
            states = int(re.search(r"VAL: 0x([0-9a-f]+)", fw[sw].cmd("regget 5310"))[1], 16)
            wrong += [f"{sw}.{f} doesn't forward" for f in PHYS if (sw == "b" or f in ("1", AT[sw])) and states >> 2 * PHYS[f] & 3 != FORWARDING]
        return wrong

    def port_of(sw):
        """Where b's table has this switch"""
        m = re.search(r"port (\d+)", fw["b"].read("l2").get(f"state.l2.{mac[sw]}/1", ""))
        return m[1] if m else "none"

    try:
        net.start(ready=PROMPT, after_boot=settings)
        mac = {sw: boot_mac(net.labs[sw].console) for sw in "abc"}
        check(len({m[:-1] for m in mac.values()}) == 3, f"the switches' addresses differ before the last digit: {mac}")
        ears.update({end: Ear(net.labs["b"].ns, net.cables[f"b.{f}"]) for end, f in AT.items()})
        for root, end, prio in (("c", "a", 4), ("a", "c", 2)):		# the root, and the switch at the other end
            fw[root].config(f"stp prio {prio}")
            until(lambda: not tree(root), 40)
            wrong = tree(root)
            check(not wrong, f"{root} is the root for all three, and the cables' ends forward {wrong or ''}")
            found = until(lambda: ping("h2", end) and port_of(end) == AT[end], 20)		# from now on b's host has its address
            heard, came, known, answered = ears[root].heard, [], [], []
            for _ in range(3):
                n = len(heard)
                if not until(lambda: len(heard) > n, 10):
                    break
                came += heard[n:n + 1]
                known.append(port_of(end))
                answered.append(ping("h2", end))
            other = [sw for sw in mac if sw != root and mac[sw] in came]
            check(len(came) == 3 and not other, f"{root}'s BPDUs have no other switch's address: {came}{f', which is that of {other[0]}' if other else ''}")
            check(found and AT[root] not in known and answered == [True] * 3,
                  f"b has {end} at port {AT[end]}, after none of them at port {AT[root]}, and it answers b's host each time: port {', '.join(known)}; {answered}")
            lost = [f"{h} to {to}" for h in ("h1", "h2", "h3") for to in IP if to != h and not ping(h, to)]
            check(not lost, f"each host reaches the other hosts and all three switches {'but for ' + ', '.join(lost) if lost else ''}")
    finally:
        for e in ears.values():		# before their interfaces go
            e.stop()
        net.stop()
    print("test_three_switches: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

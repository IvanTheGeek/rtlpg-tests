#!/usr/bin/env python3
"""test_many_hosts.py - the switch goes on while many hosts come or go at once.

    net/test_many_hosts.py IMAGE [--rtlsim build/rtlsim]

Two Linux hosts on front ports 1 and 2 of a switch on OVS (tools/rtlswitch.py).
Host 1 also sends frames from 2,000 other addresses, as if as many hosts were
behind its port. The switch learns them, but for a few whose place in its table
is taken, and each gets a few rules in Open vSwitch. Then Open vSwitch connects
anew, and gets all rules again. The port's cable is pulled and put back, and the
switch forgets all hosts and learns them again. Last, the rules by which it knows
who is there go all at once, as when all hosts have been silent for 5 minutes:
Open vSwitch tells rtlsim of each, and the switch forgets them.

Open vSwitch reads nothing while many of its own messages wait for room, so
rtlsim has to take them while it waits to send its rules. Otherwise each waits
for the other, and the whole simulated switch stands still. After 10 s, Open
vSwitch would give up and connect anew. Not in this test, so that it shows.
Needs sudo; skipped without it.
"""
import argparse, os, re, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Lab
from privovs import sudo
from console import PROMPT
import fwcli
from waits import until

failures = 0
SW_IP, HOSTS = "192.168.2.2", {"1": "192.168.2.11/24", "2": "192.168.2.12/24"}
MANY = 2000
# as root in host 1's namespace: a frame for host 2's MAC from each address, always the same ones. Not too fast, or Open vSwitch drops some
SEND = """
import random, socket, sys, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind(("eth0", 0))
r = random.Random(1)
for i in range(int(sys.argv[1])):
    s.send(bytes.fromhex(sys.argv[2]) + b"\\x0a\\x07" + r.randbytes(4) + b"\\x88\\xb5" + bytes(46))
    if i % 50 == 49:
        time.sleep(0.01)
"""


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
        print("many_hosts: no passwordless sudo, skipped")
        return 0
    lab = Lab(a.image, name=f"m{os.getpid() % 100000}", hosts=HOSTS, rtlsim=a.rtlsim, console=True, stderr=open(os.devnull, "w"))

    def attach():
        """Open vSwitch connects to rtlsim, and stays however long it hears nothing"""
        lab.ovs.vsctl("del-controller", lab.name)
        lab.ovs.vsctl("set-controller", lab.name, f"unix:{lab.sock}", "--", "set", "controller", lab.name, "inactivity_probe=0")

    def ns(front, *cmd, **kw):
        return sudo("ip", "netns", "exec", lab.host_ns(front), *cmd, **kw)

    def answers():
        """The switch answers host 2. The answer comes behind the rules, so Open vSwitch has all of them by then"""
        return until(lambda: ns("2", "ping", "-q", "-c", "1", "-i", "0.2", "-w", "10", SW_IP, check=False).returncode == 0)

    def known():
        return len(set(re.findall(r"dl_(?:src|dst)=(0a:07:[0-9a-f:]{11})", lab.ovs.ofctl("dump-flows", lab.name))))

    try:
        lab.start(attach=False)
        check(lab.console.expect(PROMPT, 60) is not None, "the image boots to its prompt")
        fwcli.FwCli(fwcli.console_sender(lab.console, timeout=60)).config(f"ip {SW_IP}")
        attach()
        answers()
        mac2 = ns("2", "cat", "/sys/class/net/eth0/address").stdout.strip().replace(":", "")

        def learned():
            """How many hosts the switch knows once they have said something, again and again if it takes that"""
            until(lambda: ns("1", sys.executable, "-c", SEND, str(MANY), mac2) and answers() and known() > MANY * 0.9)
            return known()

        many = learned()
        check(many > MANY * 0.9, f"{MANY} hosts on port 1 say something: the switch knows {many}")
        attach()
        check(answers() and known() == many, "Open vSwitch connects anew: the switch answers a ping, and still knows them all")
        ns("1", "ip", "link", "set", "eth0", "down")
        check(until(lambda: not known()) and answers(), "their cable is pulled: it forgets them all, and answers a ping")
        ns("1", "ip", "link", "set", "eth0", "up")
        many = learned()
        check(many > MANY * 0.9, f"it is back, and they say something: the switch knows {many}")
        lab.ovs.ofctl("del-flows", lab.name, "dl_src=0a:07:00:00:00:00/ff:ff:00:00:00:00")
        check(until(lambda: not known()) and answers(), "the rules for all of them go at once: it forgets them, and answers a ping")
    finally:
        lab.stop()
    print(f"test_many_hosts: {'ALL PASS' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

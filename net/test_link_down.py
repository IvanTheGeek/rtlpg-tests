#!/usr/bin/env python3
"""test_link_down.py - the switch forgets the addresses of a port whose cable is pulled: a computer that moves is reached.

    net/test_link_down.py IMAGE [--rtlsim build/rtlsim]

Hosts h1 and h2 on ports 1 and 2 of a switch (tools/rtlswitch.py Net), nothing
on port 3. They talk; then h2's cable goes from port 2 to port 3 (h3 comes up
there, with h2's MAC and IP address). It says nothing by itself. The firmware's
l2 command (lib/fwcli.py) and h1's next pings tell what the switch makes of it:
- with the cable out, it knows h1 alone, and the chip's count of port 2's addresses is 0, as it was seen on an RTL8373;
- h1, which still has h2's MAC, reaches it on port 3, where the switch then has it.
Then something else is plugged in there that sends one frame, as soon as it can:
the switch knows it, too.
Port 1, switched off in the firmware, has nobody either.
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
SW_IP, H1, H2 = "192.168.2.2", "192.168.2.11", "192.168.2.12"
ONE = "02:00:00:00:00:01"
ONE_FRAME = f"""
import socket, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind(("eth0", 0))
print("ready", flush=True)
while True:
    try:
        s.send(b"\\xff" * 6 + bytes.fromhex("{ONE.replace(":", "")}") + b"\\x88\\xb5" + bytes(46))
        break
    except OSError:		# no link yet
        time.sleep(0.0005)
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
        print("link_down: no passwordless sudo, skipped")
        return 0
    net = Net(a.image, {"switches": {"a": {}}, "hosts": {"h1": {"port": "a.1", "ip": H1 + "/24"},
                                                         "h2": {"port": "a.2", "ip": H2 + "/24"}, "h3": {"port": "a.3"}}},
              a.rtlsim, prefix=f"d{os.getpid() % 10000}", stderr=open(os.devnull, "w"))

    def eth0(host, *what):
        net.sh(host, "ip", "link", "set", "eth0", *what, check=True)

    def reached():
        return net.sh("h1", "ping", "-c", "3", "-i", "0.2", "-W", "1", H2).returncode == 0

    def known():
        """The hosts' ports, as the firmware's l2 has them"""
        l2 = {p.lower(): v for p, v in fw.read("l2").items()}
        rows = {h: re.search(r"\bport (\d+)", l2.get(f"state.l2.{mac}/1", "")) for h, mac in macs.items()}
        return {h: int(r.group(1)) for h, r in rows.items() if r}

    def in_force():
        """Open vSwitch does what the firmware has set"""
        settled(net.labs["a"], net.host_ns("h1"), SW_IP)

    def link(port, up):
        """Until the firmware has that port's link so. The older one's list of addresses never ends if the first one goes meanwhile"""
        until(lambda: fw.read("stat").get(f"state.port.{port}.link") == ("up" if up else "down"))

    def counts():
        """The ports' counts of learned addresses, as the firmware shows them, without those that are 0"""
        return {int(p.split(".")[2]): int(v) for p, v in fw.read("stat").items() if p.endswith(".macs") and v != "0"}
    try:
        net.start(ready=PROMPT)
        eth0("h3", "down")
        macs = {h: net.sh(h, "cat", "/sys/class/net/eth0/address").stdout.strip() for h in ("h1", "h2")}
        fw = fwcli.FwCli(fwcli.console_sender(net.labs["a"].console))
        fw.config(f"ip {SW_IP}")
        in_force()
        ok, got = until(reached), becomes(known, {"h1": 1, "h2": 2})
        check(ok and got == {"h1": 1, "h2": 2}, f"h1 and h2 talk: the switch has them on ports 1 and 2 {got}")
        before = becomes(counts, {1: 1, 2: 1})
        net.sh("h1", "ip", "neigh", "change", H2, "dev", "eth0", "nud", "permanent", check=True)	# it won't ask again

        eth0("h2", "down")
        link(2, False)
        got = becomes(known, {"h1": 1})
        check(got == {"h1": 1}, f"h2's cable is pulled: the switch knows h1 alone {got}")
        after = becomes(counts, {1: 1})
        check((before, after) == ({1: 1, 2: 1}, {1: 1}), f"the chip counted an address on each port, and now none on port 2 {before} {after}")

        eth0("h3", "address", macs["h2"])
        eth0("h3", "up")
        net.sh("h3", "ip", "addr", "add", H2 + "/24", "dev", "eth0", check=True)
        check(until(reached), "in port 3 again, and silent: h1 reaches it")
        got = becomes(known, {"h1": 1, "h2": 3})
        check(got == {"h1": 1, "h2": 3}, f"the switch has it on port 3 {got}")

        macs["one"], right = ONE, 0
        for _ in range(8):		# most often it is there before the news of its link, and now and then after
            eth0("h3", "down")
            link(3, False)
            in_force()
            p = subprocess.Popen(["sudo", "ip", "netns", "exec", net.host_ns("h3"), "python3", "-c", ONE_FRAME], stdout=subprocess.PIPE, text=True)
            p.stdout.readline()
            eth0("h3", "up")
            p.communicate()
            link(3, True)
            in_force()
            right += known() == {"h1": 1, "one": 3}
        check(right == 8, f"something else in port 3, and its one frame, 8 times: the switch has it there {right} times")

        fw.config("port 1 off")
        link(1, False)
        got = becomes(known, {"one": 3})
        check(got == {"one": 3}, f"port 1 switched off: h1 is gone, too {got}")
    finally:
        net.stop()

    print(f"test_link_down: {'ALL PASS' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

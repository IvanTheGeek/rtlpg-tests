#!/usr/bin/env python3
"""test_two_ports.py - a loop brings a computer's frames in at a second port: the switch has the computer there.

    net/test_two_ports.py IMAGE [--rtlsim build/rtlsim]

Linux hosts on front ports 1 and 2 of a switch on OVS (tools/rtlswitch.py), and a
cable from port 3 to port 4, which is in spanning tree's learning state, set with
the CLI's regset: it passes nothing, but learns who sends. So each broadcast of
host 1's comes in twice, at port 1 and microseconds later at port 4:
- ten times, one after the other, the switch has host 1 at port 4 then, and what
  host 2 has for it goes to nobody;
- host 1 sends a frame to host 2 alone, and is reached again;
- 300 more of these arrive, each once, and by then Open vSwitch passes them by
  itself: it had told rtlsim of each while the address could still be moving;
- the next broadcast takes host 1 to port 4 once more.
An RTL8372 lost what was for such a host, too, all of it.

Host 2 knows the switch's address for good: a question to all would come round
the loop as well, and take its own address to port 4.
Needs sudo; skipped without it.
"""
import argparse, collections, itertools, os, re, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
from console import PROMPT
import fwcli
from test_port_states import LEARNING, Host
from waits import becomes, settled, until

failures = 0
SW_IP = "192.168.2.2"
SHIFT = 2 * 7		# front port 4's two bits in MSTP_STATES: it is the SWTG024AS's physical port 7
ONE, TWO = "02eeee00000a", "02eeee00000b"		# the hosts' addresses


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
        print("two_ports: no passwordless sudo, skipped")
        return 0
    topo = {"switches": {"a": {}}, "links": [["a.3", "a.4"]],
            "hosts": {f"h{n}": {"port": f"a.{n}", "ip": f"192.168.2.1{n}/24"} for n in (1, 2)}}
    net = Net(a.image, topo, a.rtlsim, prefix=f"w{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
    lab, h1, h2 = net.labs["a"], None, None
    new = (f"02eeee0001{n:02x}" for n in itertools.count(1))

    def typed(line):
        """The answer to a command that the firmware has got whole, as its echo shows"""
        return until(lambda: line in (answer := fw.cmd(line)) and answer)

    def register():
        """All ports' states"""
        return int(re.search(r"VAL: 0x([0-9a-f]{8})", typed("regget 5310"))[1], 16)

    def cable(up):
        """Plugs it in, or pulls it, and the firmware has seen that"""
        net.link("a.3", up)
        return until(lambda: {fw.read("stat").get(f"state.port.{f}.link") for f in "34"} == {"up" if up else "down"})

    def port_of(mac):
        """Where the firmware's l2 has it, or None"""
        l2 = {p.lower(): v for p, v in fw.read("l2").items()}
        m = re.search(r"\bport (\d+)", l2.get(f"state.l2.{':'.join(re.findall('..', mac))}/1", ""))
        return m and m[1]

    # On a busy machine the later frame of two can overtake: Linux has moved the
    # sender to another processor. So what is to come gets up to 10 s after it.
    def where():
        """Where the switch has host 1, once it knows who sent a later frame on the same way"""
        mac = next(new)
        h1.send(mac)
        until(lambda: port_of(mac))
        return becomes(lambda: port_of(ONE), "4", 10)

    def reached(wanted):
        """Does host 1 get what host 2 has for it, by what the switch knows now? Not if a later frame is there without that one"""
        settled(lab, net.host_ns("h2"), SW_IP)
        n, later = h2.send(TWO, to=ONE), h2.send(next(new))
        until(lambda: later in h1.heard())
        return becomes(lambda: n in h1.heard(), wanted, 10)

    try:
        def boot(net):
            nonlocal fw
            fw = fwcli.FwCli(fwcli.console_sender(lab.console))
            fw.config(f"ip {SW_IP}")
        fw = None
        net.start(ready=PROMPT, after_boot=boot)
        cable(False)
        typed(f"regset 5310 {register() & ~(3 << SHIFT) | LEARNING << SHIFT:08x}")
        settled(lab, net.host_ns("h2"), SW_IP)
        mac = net.sh("h2", "ip", "neigh", "show", SW_IP).stdout.split()[4]
        net.sh("h2", "ip", "neigh", "replace", SW_IP, "lladdr", mac, "dev", "eth0", "nud", "permanent", check=True)
        h1, h2 = Host(lab, "1"), Host(lab, "2")
        ready = cable(True) and register() >> SHIFT & 3 == LEARNING
        check(ready, "the cable from port 3 to port 4 is in, and port 4 is learning")

        got = []
        for _ in range(10):
            h1.send(ONE)
            got.append((where(), reached(False)))
        check(got == [("4", False)] * 10, "ten broadcasts of host 1's, each in at port 4, too: the switch has host 1 there each time, and nobody "
              f"gets what host 2 has for it {got}")

        h1.send(ONE, to=TWO)
        got = until(lambda: port_of(ONE) == "1"), reached(True)
        check(got == (True, True), f"host 1 sends a frame to host 2 alone: known at port 1, and reached {got}")

        sent = []
        for _ in range(6):		# host 2's socket has room for 200 and some
            sent += [h1.send(ONE, to=TWO) for _ in range(50)]
            until(lambda: sent[-1] in h2.heard())
        times = collections.Counter(collections.Counter(h2.heard())[n] for n in sent)
        mine = f"dl_src={':'.join(re.findall('..', ONE))}"
        alone = until(lambda: not any(mine in l and "CONTROLLER" in l for l in lab.ovs.ofctl("dump-flows", lab.name).splitlines()))
        check(times == {1: 300} and alone, f"300 more of these: each arrives once, and Open vSwitch then passes them by itself {dict(times), alone}")

        h1.send(ONE)
        got = where(), reached(False)
        check(got == ("4", False), f"one to all again: at port 4 {got}")
    finally:
        for h in h1, h2:
            if h:
                h.p.stdin.close()	# its loop ends
        net.stop()
    print("test_two_ports: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

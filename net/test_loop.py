#!/usr/bin/env python3
"""test_loop.py - loop detection (RLDP): a cable from a switch to itself.

    net/test_loop.py IMAGE [--rtlsim build/rtlsim]

One switch, hosts h1 and h2 on fronts 1 and 2, a cable between fronts 3 and 4
that starts unplugged. With "loop on" and the cable plugged in, the RLDP
engine (ovs-rtlpg's src/sys/rldp.cpp) sees its own probe come back, and the
firmware blocks the higher port. Checks:
- the firmware reports the loop and blocks front 4 (MSTP_STATES);
- a broadcast from h1 reaches h2 once and doesn't come back: the blocked port
  stops the loop;
- h1 still reaches the switch, and the web UI shows the loop: in /loop.json,
  or in what the object-model UI asks for by POST /cli;
- unplugging: the firmware reports the loop gone and unblocks;
- with STP on, a loop is reported but nothing blocked;
- "loop off" forgets it, "loop on" finds it again.
Skipped on an image without the "loop" command, and without sudo.
"""
import argparse, os, re, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
import fwcli, translate
from console import PROMPT
from waits import settled, until

failures = 0
SW_IP, H1_IP, H2_IP = "192.168.2.2", "192.168.2.11", "192.168.2.12"
PHYS = {"3": 6, "4": 7}		# fronts 3 and 4 on the SWGT024 board
MSTP_STATES, RLDP_CTRL, RLDP_LOOPED = "5310", "106c", "1090"

# In a host's namespace: one broadcast with this word in it, and the copies of "one" that have come when stdin ends, a thousand
# at most, with a line for each "end", or if there is none for a minute. The EtherType is one for local use; 0x88b5, the other,
# is the object-model firmware's own announcements'
SEND = r"""
import socket, sys
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind(("eth0", 0))
s.send(b"\xff" * 6 + bytes.fromhex("020000000b01") + b"\x88\xb6" + sys.argv[1].encode() + bytes(43))
"""
HEAR = r"""
import select, socket, sys
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x88b6))
s.bind(("eth0", 0x88b6))
print("ready", flush=True)
n = 0
while s in (r := select.select([s, sys.stdin], [], [], 60)[0]) and n < 1000 or sys.stdin not in r:
    if not r or s.recv(100)[14:17] == b"end":
        print("end", flush=True)
    else:
        n += 1
print(n)
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def reg(fw, addr):
    m = re.search(r"VAL: 0x([0-9a-f]+)", fw.cmd(f"regget {addr}"))
    return int(m.group(1), 16) if m else 0


def states(fw):
    """MSTP_STATES' two bits for fronts 3 and 4: 1 blocking, 3 forwarding"""
    return [reg(fw, MSTP_STATES) >> (2 * PHYS[f]) & 3 for f in "34"]


def says(net, act, pattern):
    """act(): whether the firmware says so on its console, from then on"""
    c = net.labs["a"].console
    start = len(c.log)
    act()

    def said():
        c.expect(b"\n", 0.5)		# takes in what there is
        return bool(re.search(pattern, c.log[start:]))
    return until(said, 120)


def broadcast(net):
    """h1 sends one: the copies that h1 and h2 hear until h2 has a last frame, and one that was sent after that. A loop's
    copies come by the thousand"""
    hear = [subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", net.host_ns(h), sys.executable, "-c", HEAR],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for h in ("h1", "h2")]
    for p in hear:
        p.stdout.readline()
    net.sh("h1", sys.executable, "-c", SEND, "one", check=True)
    for _ in range(2):
        net.sh("h1", sys.executable, "-c", SEND, "end", check=True)
        hear[1].stdout.readline()
    return [int(p.communicate()[0].split()[-1]) for p in hear]


def web(net, fw, path):
    """A page of the web UI as {path: value}, the same for either firmware (translate.py); its reply if that isn't one"""
    m, what = translate.find_page(path, fw.canon)
    objs = what.objs & fw.canon
    url, body = f"http://{SW_IP}", []
    if fw.om:
        path, body = "/cli", ["--data-binary", "\n".join(what.gets(m, fw.r, objs)) + "\n"]
    curl = ["-s", "-m", "60", "-b", ""]
    r = net.sh("h1", "curl", *curl, "-o", "/dev/null", "-d", "pwd=1234", url + "/login", "--next", "-i", *curl, *body, url + path, timeout=130)
    reply = r.stdout.replace("\r", "")
    v, _ = what.new(reply, m, fw.r, objs) if fw.om else what.parse(reply, m, fw.r)
    return what.post(v, m, fw.r) or reply


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("loop: no passwordless sudo, skipped")
        return 0
    topo = {"switches": {"a": {}},
            "links": [["a.3", "a.4"]],
            "hosts": {"h1": {"port": "a.1", "ip": H1_IP + "/24"}, "h2": {"port": "a.2", "ip": H2_IP + "/24"}}}
    net = Net(a.image, topo, a.rtlsim, prefix=f"l{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
    try:
        fw = None

        def address(net):
            nonlocal fw
            fw = fwcli.FwCli(fwcli.console_sender(net.labs["a"].console))
            fw.config(f"ip {SW_IP}")

        def cable(up):
            return lambda: net.link("a.3", up)
        net.start(ready=PROMPT, after_boot=address)
        net.link("a.3", False)
        until(lambda: all(fw.read("stat").get(f"state.port.{f}.link") == "down" for f in PHYS))
        fw.config("loop on")
        if not reg(fw, RLDP_CTRL) & 1:
            print("loop: the image has no loop detection, skipped")
            return 0
        check(says(net, cable(True), rb"Loop: port 3 to port 4, blocking port 4"),
              "plugged in: the firmware reports the loop and blocks port 4")
        got = states(fw)
        check(got == [3, 1], f"MSTP_STATES: port 3 forwarding, port 4 blocking {got}")
        settled(net.labs["a"], net.host_ns("h1"), SW_IP)
        got = broadcast(net)
        check(got == [0, 1], f"a broadcast from h1 doesn't come back through the loop, and reaches h2 once {got}")
        r = net.sh("h1", "ping", "-c", "3", "-i", "0.3", "-W", "2", SW_IP)
        check(r.returncode == 0, "h1 still reaches the switch")
        got = web(net, fw, "/loop.json")
        check(got == {"loop.enabled": "on", "stp.enabled": "off", "state.loop.looped": "3,4", "state.loop.blocked": "4"},
              f"the web UI says so {got}")

        check(says(net, cable(False), rb"Loop on port 4 gone"), "unplugged: the firmware reports the loop gone")
        got = states(fw)
        check(got == [3, 3], f"and unblocks port 4 {got}")

        fw.config("stp on")
        check(says(net, cable(True), rb"Loop: port 3 to port 4 \(STP is on: not blocked\)")
              and fw.read("loop show").get("state.loop.blocked") == "none",
              "with STP on, a loop is reported, not blocked by RLDP")
        fw.config("loop off")
        check(reg(fw, RLDP_LOOPED) == 0 and says(net, lambda: fw.config("loop on"), rb"Loop: port 3 to port 4 \(STP is on"),
              "loop off: the chip has forgotten the loop, and loop on finds it again")
    finally:
        net.stop()
    print("test_loop: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

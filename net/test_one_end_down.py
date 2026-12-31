#!/usr/bin/env python3
"""test_one_end_down.py - a host keeps its link, and gets nothing through, while the switch's port alone is down.

    net/test_one_end_down.py IMAGE [--rtlsim build/rtlsim]

A copper module in an SFP cage has a PHY of its own, which holds the link with
the host whatever the switch does; and the chip can force the link of a port's
MAC down, of which the host sees nothing (register 0x6344, and 4 on for each
port). Host h1 is on front port 1, copper, h2 in cage 1 with a copper module for
10G, h3 on front port 2.
- They reach each other, and the firmware has h2's port at 10G.
- The cage's SerDes off, by its register, as a firmware switches such a port
  off: the firmware says that the port is down, h2 still has its link, and no
  frame gets from h2 to h3 or back: h2 has counted none of h3's pings. On an
  RTL8372 a computer behind such a module kept its link all of 12 times.
- The MAC of h1's port forced down: the same there.
- Spanning tree's frames get no further than others: Open vSwitch lets them in at
  a port that takes nothing. The chip is told to pass them on like others here.
- The firmware's port counters have none of what the host sends then, though Open
  vSwitch does count it.
- Each back: all as before.
Needs sudo; skipped without it.
"""
import argparse, json, os, re, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
import mksfp
from privovs import sudo
from rtlswitch import DEFAULT_BOARD, Lab
import fwcli
from console import PROMPT
from waits import settled, until

SDS_MODES, MAC_FORCE, BPDUS = 0x7b20, 0x6344, 0x4ecc
failures = 0
SWITCH, IP = "192.168.2.2", {"h1": "192.168.2.11", "h2": "192.168.2.12", "h3": "192.168.2.13"}
SOCKET = "import socket, sys; s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0x300); s.bind(('eth0', 0)); "
SEND = SOCKET + "s.send(bytes.fromhex('0180c2000000 020000000b01 0026 424203') + sys.argv[1].encode() * 43)"
LISTEN = SOCKET + '''s.settimeout(60); print("ready", flush=True); seen = ""
while seen.count(".") < 2:
    f = s.recv(2000)
    if f[:6].hex() == "0180c2000000":
        seen += chr(f[17])
        if f[17] == 46:
            print(seen, flush=True)'''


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
        print("one_end_down: no passwordless sudo, skipped")
        return 0
    ports = json.load(open(DEFAULT_BOARD))["ports"]
    cage = next(p for p in ports if p.get("sfp", {}).get("slot") == 1)
    front = {"h1": "1", "h2": cage["front"], "h3": "2"}
    phys = {h: next(p["phys"] for p in ports if p["front"] == f) for h, f in front.items()}
    d = tempfile.TemporaryDirectory()
    with open(os.path.join(d.name, "copper.bin"), "wb") as f:
        f.write(mksfp.eeprom("10g", copper=True))
    lab = Lab(a.image, name=f"o{os.getpid() % 10000}", hosts={front[h]: ip + "/24" for h, ip in IP.items()}, rtlsim=a.rtlsim, console=True,
              extra=["--sfp", f"1={f.name}"], stderr=open(os.devnull, "w"))

    def reaches(one, other):
        return sudo("ip", "netns", "exec", lab.host_ns(front[one]), "ping", "-c", "2", "-i", "0.2", "-W", "1", IP[other], check=False).returncode == 0

    def counted(one, other):
        """The frames that the firmware has counted from one host, when it has those that another sends now"""
        frames = lambda h: int(fw.read("stat")[f"state.port.{front[h]}.rx_good"])
        had = frames(other)
        reaches(other, "h3")
        until(lambda: frames(other) > had)
        return frames(one)

    def bpdus(one, other):
        """What h3 gets of three spanning tree frames from one host, sorted. All have come, once a last one from another host has, and
        another that was sent after that: Open vSwitch takes port after port, so the first can overtake them"""
        settled(lab, lab.host_ns(front["h3"]), SWITCH)
        cmd = lambda h, *c: ["ip", "netns", "exec", lab.host_ns(front[h]), sys.executable, "-c", *c]
        with subprocess.Popen(["sudo", "-n", *cmd("h3", LISTEN)], stdout=subprocess.PIPE, text=True) as p:
            p.stdout.readline()
            for _ in range(3):
                sudo(*cmd(one, SEND, "x"))
            for _ in range(2):
                sudo(*cmd(other, SEND, "."))
                seen = p.stdout.readline().strip()
            return "".join(sorted(seen))

    def carrier(host):
        """Whether the host's own port has a link"""
        return sudo("ip", "netns", "exec", lab.host_ns(front[host]), "cat", "/sys/class/net/eth0/carrier", check=False).stdout.strip() == "1"

    def pinged(host):
        """How many pings of others the host has got, by its own count"""
        snmp = sudo("ip", "netns", "exec", lab.host_ns(front[host]), "cat", "/proc/net/snmp").stdout
        return int(dict(zip(*(l.split() for l in snmp.splitlines() if l.startswith("Icmp:"))))["InEchos"])

    def link(host):
        """What the firmware says of the host's port"""
        v = fw.read("stat")
        return v.get(f"state.port.{front[host]}.link"), v.get(f"state.port.{front[host]}.speed")
    try:
        lab.start(attach=False)
        if not lab.console.expect(PROMPT, 60):
            raise RuntimeError("no prompt")
        fw = fwcli.FwCli(fwcli.console_sender(lab.console))
        fw.config(f"ip {SWITCH}")
        fw.send(f"regset {BPDUS:04x} 00000000")
        lab.attach()
        for h in IP:
            settled(lab, lab.host_ns(front[h]), SWITCH)
        ok = until(lambda: link("h2") == ("up", "10g"))
        check(ok and until(lambda: reaches("h1", "h3") and reaches("h2", "h3")), f"h1 and h2 reach h3, h2 through a copper module for 10G: {link('h2')}")

        def side(host, register, down, up, what):
            other = {"h1": "h2", "h2": "h1"}[host]
            fw.send(f"regset {register:04x} {down:08x}")
            ok = until(lambda: link(host)[0] == "down")
            settled(lab, lab.host_ns(front["h3"]), SWITCH)
            pings = pinged(host)
            frames = counted(host, other)
            got = carrier(host), reaches(host, "h3"), reaches("h3", host), until(lambda: reaches(other, "h3")), carrier(host), link(host)[0]
            check(ok and got == (True, False, False, True, True, "down"),
                  f"{what}: the firmware has the port of {host} down, {host} has its link, and doesn't reach h3, nor h3 {host}; {other} reaches h3 {got}")
            got = pinged(host) - pings
            check(got == 0, f"... and none of h3's pings gets to {host} {got}")
            got = bpdus(host, other)
            check(got == "..", f"... nor do three spanning tree frames from {host}; two from {other} do {got!r}")
            got = frames, counted(host, other)
            check(got[0] == got[1], f"... and the firmware has counted none of them {got}")
            fw.send(f"regset {register:04x} {up:08x}")
            ok = until(lambda: link(host)[0] == "up")
            ok = ok and until(lambda: reaches(host, "h3") and reaches("h3", host))
            got = bpdus(host, other)
            check(ok and got == "..xxx", f"... and back: as before {ok}, and h3 gets spanning tree's frames from there, too {got!r}")
        was = int(re.search(r"VAL: 0x([0-9a-f]{8})", fw.send(f"regget {SDS_MODES:04x}"))[1], 16)
        side("h2", SDS_MODES, was | 0x1f << 5, was, "the cage's SerDes off")
        side("h1", MAC_FORCE + 4 * phys["h1"], 0x195, 0x194, "the MAC of port 1 forced down")
    finally:
        lab.stop()
        d.cleanup()
    print("test_one_end_down: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

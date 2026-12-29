#!/usr/bin/env python3
"""test_switching.py - the front ports switch, as the firmware configures them.

    net/test_switching.py IMAGE [--rtlsim build/rtlsim]

Three Linux hosts on front ports 1-3 of a switch on OVS (tools/rtlswitch.py),
configured only through the firmware's CLI
(lib/fwcli.py: the old commands, or their set/apply on an object-model image). Checks:
- hosts reach each other through the bridge, and the firmware's l2 command
  shows their MACs, learned on their ports;
- a known unicast doesn't flood: the third host doesn't see it;
- OVS makes a new connection to rtlsim: hosts that keep talking stay known;
- port isolation (isolate 1 3): port 1 reaches port 3 but not port 2; off again;
- VLANs: PVID 10 on ports 2 and 3 (vlan 10 2 3) splits them from port 1,
  and a tagged VLAN (vlan 20 1t 3t) carries 802.1Q between hosts 1 and 3;
- ageing (--ageing 3): learned entries leave the l2 table once idle.
Needs sudo; skipped without it.
"""
import argparse, os, re, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "../fw"))
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from console import PROMPT
import fwcli
from rtlswitch import Lab
from privovs import sudo
from waits import settled, until

failures = 0
SW_IP = "192.168.2.2"
HOSTS = {"1": "192.168.2.11", "2": "192.168.2.12", "3": "192.168.2.13"}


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
        print("switching: no passwordless sudo, skipped")
        return 0

    trace = tempfile.NamedTemporaryFile("w")	# rtlsim's
    lab = Lab(a.image, name=f"t{os.getpid() % 100000}", hosts={f: f"{ip}/24" for f, ip in HOSTS.items()},
              extra=["--ageing", "3", "--trace-of"],
              rtlsim=a.rtlsim, console=True, stderr=trace)
    c = None

    def nsx(front, *cmd, check=False):
        return sudo("ip", "netns", "exec", lab.host_ns(front), *cmd, check=check, timeout=30)

    def ping(src, dst_ip, n=2):
        return nsx(src, "ping", "-c", str(n), "-i", "0.2", "-W", "1", dst_ip).returncode == 0

    def reaches(src, dst_ip):	# sooner or later
        return until(lambda: ping(src, dst_ip))

    def in_force(front="3"):
        settled(lab, lab.host_ns(front), SW_IP)

    def l2():	# the l2 table, as "path value" text, either firmware's
        return "\n".join(f"{p} {v}" for p, v in fw.read("l2").items())

    def told():
        """What the switch has learned and aged out of the hosts so far, in order, as rtlsim's trace has it"""
        with open(trace.name) as f:
            return [(what, mac + vlan) for what, mac, vlan in re.findall(r"FAB: (learned|aged out) (\S+)( VLAN \d+)", f.read()) if mac in macs.values()]

    def aged_out():
        """All of them. The l2 table isn't read before: the older firmware's list never ends if the first address goes meanwhile"""
        return all(what == "aged out" for what in {who: what for what, who in told()}.values())

    def in_time(look):
        """What look() says. On a busy machine it may take longer than the 3 s after which an address ages out: then once more"""
        for _ in range(20):
            before, said = len(told()), look()
            if not any(what == "aged out" for what, _ in told()[before:]):
                break
        return said

    def reached():
        """Whether they all reach each other, and the l2 table when rtlsim has what they sent"""
        ok = reaches("1", HOSTS["2"]) and reaches("1", HOSTS["3"]) and reaches("2", HOSTS["3"])
        in_force()
        return ok, l2()

    def sniffed():
        """What port 3 sees while host 1 pings host 2, up to the ping for host 3 that comes after that; and whether they reach each other"""
        reaches("1", HOSTS["2"])
        in_force()		# rtlsim has their addresses a moment before Open vSwitch has the rules for them
        sniff = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", lab.host_ns("3"), "tcpdump", "-l", "-n", "-i",
                                  "eth0", "icmp"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        while "listening" not in (line := sniff.stderr.readline()) and line:
            pass
        ok, seen = ping("1", HOSTS["2"], 5) and reaches("1", HOSTS["3"]), ""
        while ok and f"> {HOSTS['3']}:" not in seen and (line := sniff.stdout.readline()):
            seen += line
        sniff.terminate()	# sudo passes it on to tcpdump
        sniff.communicate()
        return ok, seen

    try:
        lab.start(attach=False)
        c = lab.console
        check(c.expect(PROMPT, 60), "boots to the prompt")
        fw = fwcli.FwCli(fwcli.console_sender(c))
        fw.config(f"ip {SW_IP}")
        macs = {}
        for f in HOSTS:
            for sysctl in ("net.ipv6.conf.all.disable_ipv6=1", "net.ipv6.conf.default.disable_ipv6=1"):
                nsx(f, "sysctl", "-q", "-w", sysctl)
            m = re.search(r"link/ether ([0-9a-f:]+)", nsx(f, "ip", "link", "show", "eth0").stdout)
            macs[f] = m.group(1) if m else "?"
        lab.attach()
        for f in HOSTS:
            in_force(f)

        ok, table = in_time(reached)
        rows = {f: re.search(re.escape(mac) + r".*", table) for f, mac in macs.items()}
        check(ok, "hosts on ports 1, 2 and 3 reach each other through the bridge")
        check(all(rows.values()), "the firmware's l2 table has the three hosts' MACs: "
              + "; ".join(r.group(0).strip() for r in rows.values() if r))

        ok, seen = in_time(sniffed)
        check(ok and HOSTS["2"] not in seen, f"a known unicast doesn't flood: port 3 sees none of 1 -> 2's pings"
              + ("" if HOSTS["2"] not in seen else f" ({seen.count(chr(10))} lines)"))

        talk = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", lab.host_ns("1"), "ping", "-q", "-i", "0.1",
                                 HOSTS["2"]], stdout=subprocess.DEVNULL)
        until(lambda: macs["1"] in (t := l2()) and macs["2"] in t)
        lab.ovs.vsctl("set-controller", lab.name, f"unix:{lab.dir}/./ofp.sock")	# the same socket: OVS connects anew
        in_force()		# an answer by the new connection
        ok = until(lambda: macs["1"] in (t := l2()) and macs["2"] in t, 20)
        talk.terminate()
        check(ok, "OVS connects anew while 1 and 2 ping: the l2 table still has both")

        fw.config("isolate 1 3")
        in_force()
        check(not ping("1", HOSTS["2"]) and reaches("1", HOSTS["3"]),
              "isolate 1 3: port 1 reaches port 3, not port 2")
        fw.config("isolate 1 off")
        check(reaches("1", HOSTS["2"]), "isolate 1 off: port 1 reaches port 2 again")

        fw.config("vlan 10 2 3", "pvid 2 10", "pvid 3 10")
        in_force("1")
        check(reaches("2", HOSTS["3"]) and not ping("1", HOSTS["2"]) and not ping("1", HOSTS["3"]),
              "PVID 10 on ports 2 and 3: they reach each other, not port 1")

        fw.config("vlan 20 1t 3t")
        for f, ip in (("1", "10.0.20.1/24"), ("3", "10.0.20.3/24")):
            nsx(f, "ip", "link", "add", "link", "eth0", "name", "eth0.20", "type", "vlan", "id", "20", check=True)
            nsx(f, "ip", "addr", "add", ip, "dev", "eth0.20", check=True)
            nsx(f, "ip", "link", "set", "eth0.20", "up", check=True)
        check(reaches("1", "10.0.20.3"), "VLAN 20 tagged on ports 1 and 3: 802.1Q frames get through")

        t = time.time()		# OVS checks idle timeouts about once a second, and a host's ARP may ask once more after 5 s
        ok, table = until(aged_out, 180), l2()
        check(ok and not any(mac in table for mac in macs.values()), f"ageing (3 s): the learned MACs leave the l2 table "
              f"{time.time() - t:.0f} s after the traffic stops")
    finally:
        lab.stop()

    print(f"test_switching: {'ALL PASS' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

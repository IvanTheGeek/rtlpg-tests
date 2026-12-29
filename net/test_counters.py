#!/usr/bin/env python3
"""test_counters.py - the port counters that the firmware shows, against the hosts' own.

    net/test_counters.py IMAGE [--rtlsim build/rtlsim]

One switch, hosts h1 to h3 on its front ports 1 to 3 (tools/rtlswitch.py Net).
What a host has sent, its port has received, and the other way round. So what
the firmware shows of a port (stat, or state.port.N on an object-model image)
has to grow by what Linux counts on the host's interface, to the frame, and
its bytes (/counters.json, or state.port.N.mib) by 4 more a frame, the FCS:

- h1 pings h2, 300 times with 1000 bytes and 100 times with 10; h3's port has
  no part in it;
- h1 pings the switch, whose answers are the CPU's own frames;
- h1 sends 200 broadcasts, which go to h2 and h3.

A fourth host reads the web page, so that this isn't among what is counted.
The two sides can't be read at the same moment, and rtlsim asks Open vSwitch
for its counts four times a second. So they are read until they have grown by
the same: where one is wrong they never have.
Skipped without sudo.
"""
import argparse, json, os, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Net
import fwcli, waits
from console import PROMPT

failures = 0
SW_IP, HOSTS = "192.168.2.2", {"h1": "1", "h2": "2", "h3": "3"}		# and their front ports
SEND = r"""
import socket, sys
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind(("eth0", 0))
for i in range(int(sys.argv[1])):
    s.send(b"\xff" * 6 + b"\x02\0\0\0\x0b\x01" + b"\x88\xb6" + bytes(int(sys.argv[2])))
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


class Counts:
    def __init__(self, net, fw):
        self.net, self.fw = net, fw
        self.then = self.begin()

    def switch(self):
        """{(port, what)}: frames in and out, bytes in and out, as the firmware shows them"""
        c, v = {}, self.fw.read("stat")
        for p in HOSTS.values():
            c[p, "in"], c[p, "out"] = (int(v[f"state.port.{p}.{x}"]) for x in ("rx_good", "tx_good"))
            if self.fw.om:
                m = self.fw.get(f"state.port.{p}.mib.0 state.port.{p}.mib.1")
                octets = [int(m[f"state.port.{p}.mib.{i}"]) for i in (0, 1)]
            else:
                octets = [int(x, 16) for x in json.loads(waits.until(lambda: self.page(f"/counters.json?port={p}")))[:2]]
            c[p, "bytes in"], c[p, "bytes out"] = octets
        return c

    def page(self, path):
        """What the web UI says there. Nothing, now and then, on a busy machine"""
        url, curl = f"http://{SW_IP}", ["-s", "-m", "60", "-b", ""]
        return self.net.sh("web", "curl", *curl, "-o", "/dev/null", "-d", "pwd=1234", url + "/login", "--next", *curl, url + path, timeout=130).stdout

    def hosts(self):
        """The same, as the hosts have it"""
        c = {}
        for h, p in HOSTS.items():
            r = self.net.sh(h, "cat", *(f"/sys/class/net/eth0/statistics/{x}" for x in ("tx_packets", "rx_packets", "tx_bytes", "rx_bytes")))
            out, in_, bytes_out, bytes_in = map(int, r.stdout.split())
            c[p, "in"], c[p, "out"], c[p, "bytes in"], c[p, "bytes out"] = out, in_, bytes_out + 4 * out, bytes_in + 4 * in_
        return c

    def both(self):
        return self.switch(), self.hosts()

    def begin(self):
        """The counts on both sides when the switch has all that passed before: once it has a frame that is longer than all of
        that. Another may pass between the two readings, the firmware's own for one, but not twice in a row"""
        last = None
        for _ in range(20):
            before = self.switch()
            self.net.sh("h1", sys.executable, "-c", SEND, "1", "1400", check=True)

            def counted():
                now = self.switch()
                return all(now[k] - before[k] >= 1400 for k in (("1", "bytes in"), ("2", "bytes out"), ("3", "bytes out")))
            waits.until(counted)
            now = self.both()
            apart = {k: n - now[1][k] for k, n in now[0].items()}
            if apart == last or waits.given_up:
                break
            last = apart
        return now

    def grown(self, act, atleast):
        """What act() has added on both sides, once it is the same, and so many frames: {(port, what): (switch, host)}"""
        act()

        def right():
            self.now = self.both()
            self.got = {k: tuple(now[k] - then[k] for now, then in zip(self.now, self.then)) for k in self.now[0]}
            return all(s == h for s, h in self.got.values()) and all(self.got[k][0] >= n for k, n in atleast.items())
        waits.until(right)
        self.then = self.now
        return self.got


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("counters: no passwordless sudo, skipped")
        return 0
    topo = {"switches": {"a": {}}, "hosts": {h: {"port": f"a.{p}", "ip": f"192.168.2.1{p}/24"} for h, p in (*HOSTS.items(), ("web", "4"))}}
    net = Net(a.image, topo, a.rtlsim, prefix=f"c{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
    try:
        fw = None

        def address(net):
            nonlocal fw
            fw = fwcli.FwCli(fwcli.console_sender(net.labs["a"].console))
            fw.config(f"ip {SW_IP}")
        net.start(ready=PROMPT, after_boot=address)
        for h in (*HOSTS, "web"):
            waits.settled(net.labs["a"], net.host_ns(h), SW_IP)
        ping = lambda ip, n, size: net.sh("h1", "ping", "-q", "-c", str(n), "-i", "0.002", "-s", str(size), ip)
        for ip in ("192.168.2.12", SW_IP):		# they know each other
            ping(ip, 3, 56)
        counts = Counts(net, fw)

        def same(what, act, atleast):
            """The switch and the hosts have counted the same, and at least so many frames on these ports"""
            got = counts.grown(act, atleast)
            wrong = {k: v for k, v in got.items() if v[0] != v[1]}
            few = {k: got[k][0] for k, n in atleast.items() if got[k][0] < n}
            said = ", ".join(f"port {p} {way} {got[p, way][0]}" for p, way in (("1", "in"), ("1", "out"), ("2", "in"), ("2", "out"), ("3", "out")))
            check(not wrong and not few, f"{what}: {said}, as the hosts have it{f'; NOT {wrong}' if wrong else ''}{f'; TOO FEW {few}' if few else ''}")
            return got
        got = same("400 pings from h1 to h2", lambda: (ping("192.168.2.12", 300, 1000), ping("192.168.2.12", 100, 10)),
                   {("1", "in"): 400, ("1", "out"): 400, ("2", "in"): 400, ("2", "out"): 400})
        check(got["3", "out"][0] < 100 and got["1", "bytes in"][0] >= 300 * 1046 + 100 * 56,
              f"h3's port has no part in it, and port 1's bytes are {got['1', 'bytes in'][0]}")
        same("100 pings from h1 to the switch", lambda: ping(SW_IP, 100, 56), {("1", "in"): 100, ("1", "out"): 100})
        same("200 broadcasts from h1", lambda: net.sh("h1", sys.executable, "-c", SEND, "200", "300", check=True), {("1", "in"): 200, ("2", "out"): 200, ("3", "out"): 200})
    finally:
        net.stop()
    print("test_counters: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

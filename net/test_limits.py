#!/usr/bin/env python3
"""test_limits.py - what a port takes in and sends out at most, and storm control: the firmware's settings hold.

    net/test_limits.py IMAGE [--rtlsim build/rtlsim]

One switch, hosts h1 to h4 on its front ports 1 to 4 (tools/rtlswitch.py Net),
the limits set in the firmware's CLI (lib/fwcli.py). Every host sends several
kinds of frames at the same time, 1,000 of each a second, and counts for a
second what comes from the others. So each count shows a limit, or that there
is none for that kind, that port or that other end:

- storm control: a limit on broadcasts, on multicast, on unknown unicast, each
  on another port, in frames or in kbit/s, holds for its kind and its port
  alone; one on multicast to a group that is in the address table, too;
- a port takes in no more than its rate of all kinds together, with drop and
  with flow control, but ARP requests get in as many as come;
- of many frames at once, one that drops the rest lets the first 64 KB in,
  whatever its rate, as an RTL8372 does. With flow control a switch has the
  sender wait and loses none; here a quarter of a second's worth gets in;
- a port sends out no more than its rate, while the others send out all of the
  same broadcasts; and so does a port of a LAG, but not the LAG's other port;
- a limit of 80 Mbit/s holds, too, though the firmware gives the chip's meter a
  burst of 8 KB, less than 1 ms of that;
- with all limits off again, everything gets through;
- TCP through a port's limit gets most of it: 3.92 of 4.1 Mbit/s on a switch, as
  RTLPlayground's doc/bandwidth.md has it.
Needs sudo; skipped without it.
"""
import argparse, json, os, re, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import DEFAULT_BOARD, Net
import fwcli
from console import PROMPT

HOSTS = (1, 2, 3, 4)			# and front ports
SIZE = 1000				# a frame's bytes, without its check sequence: 125 a second are 1 Mbit/s
KINDS = ("broadcast", "multicast", "unknown", "known", "group", "ARP request", "ARP reply", "many")
failures = 0
# In a host's namespace, from START on for 1.7 s: sends SPEED frames a second of each kind, and counts by kind and sender
# what comes in the second that begins half a second later, when every bucket is empty. The source address has the kind
# and the sender; an address of its own is where "known" frames go, to h4, or from there to h1. "many" are broadcasts
# from 32 senders. A frame's EtherType is one for local use
TRAFFIC = """
import json, os, socket, sys, time
me, kinds, start, speed = int(sys.argv[1]), json.loads(sys.argv[2]), float(sys.argv[3]), int(sys.argv[4])
def src(host, kind, n=0): return bytes((2, 0xee, 0, kind, host, n))
def arp(op): return b"\\x08\\x06\\0\\x01\\x08\\0\\x06\\x04\\0" + bytes((op,)) + bytes(6) + bytes((10, 9, 9, me)) + bytes(6) + bytes((10, 9, 9, 99))
TO = {0: b"\\xff" * 6, 1: bytes((3, 0, 0, 0, 0, 1)), 2: bytes((2, 0xdd, 0, 0, 0, 1)), 3: src(1 if me == 4 else 4, 99),
      4: b"\\x01\\x00\\x5e\\x01\\x02\\x03", 5: b"\\xff" * 6, 6: b"\\xff" * 6, 7: b"\\xff" * 6}
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.setsockopt(socket.SOL_SOCKET, 33, 1 << 24)	# SO_RCVBUFFORCE
s.bind(("eth0", 3))
s.send(TO[0] + src(me, 99) + b"\\x88\\xb6" + bytes(46))
if os.fork() == 0:
    tail = {k: ({5: arp(1), 6: arp(2)}.get(k, b"\\x88\\xb6")).ljust(%d - 12, b"\\0") for k in kinds}
    i = 0
    while (late := time.time() - start) < 1.7:
        if late * speed < i:
            time.sleep(0.001)
            continue
        for k in kinds:
            s.send(TO[k] + src(me, k, i %% 32 if k == 7 else 0) + tail[k])
        i += 1
    os._exit(0)
got = {}
s.settimeout(0.1)
while (now := time.time()) < start + 1.6:
    try:
        f, (_, _, how, _, _) = s.recvfrom(64)
    except TimeoutError:
        continue
    if how != 4 and f[6:9] == b"\\x02\\xee\\0" and start + 0.5 <= now < start + 1.5:	# not one that this host sends
        k = f"{f[9]} {f[10]}"
        got[k] = got.get(k, 0) + 1
print(json.dumps(got))
""" % SIZE
# 80 frames of 1,500 bytes, as fast as they go, about what Open vSwitch's socket for a port can hold, and the time before the
# first; and at another host how many came in, and the time after the last
AT_ONCE = """
import socket, sys, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x88b7))
s.bind(("eth0", 0x88b7))
if sys.argv[1] == "send":
    print(time.monotonic(), flush=True)
    for _ in range(80):
        s.send(b"\\xff" * 6 + bytes((2, 0xee, 0, 8, 0, 1)) + b"\\x88\\xb7" + bytes(1486))
    sys.exit()
s.settimeout(10)
print("ready", flush=True)
n = last = 0
try:
    while True:
        s.recv(64)
        n, last = n + 1, time.monotonic()
        s.settimeout(0.3)
except TimeoutError:
    print(n, last)
"""
# 5 s of TCP: how much got through in the last 4
RECEIVE = """
import socket, time
s = socket.create_server(("", 5001))
print("ready", flush=True)
c, _ = s.accept()
c.settimeout(0.5)
start, n = time.time(), 0
while (t := time.time() - start) < 5:
    try:
        got = len(c.recv(65536))
    except TimeoutError:
        continue
    n += got * (t >= 1)
print(n * 8 / 4000)
"""
SEND = """
import socket, sys
s = socket.create_connection((sys.argv[1], 5001))
try:
    while True:
        s.sendall(bytes(65536))
except OSError:
    pass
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
        print("limits: no passwordless sudo, skipped")
        return 0
    net = Net(a.image, {"switches": {"s": {}}, "hosts": {f"h{n}": {"port": f"s.{n}", "ip": f"192.168.2.1{n}/24"} for n in HOSTS}},
              a.rtlsim, prefix=f"m{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
    phys = {int(p["front"]): p["phys"] for p in json.load(open(DEFAULT_BOARD))["ports"] if p["front"].isdigit()}

    def start(host, script, *args):
        return subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", net.host_ns(host), sys.executable, "-c", script, *map(str, args)],
                                stdout=subprocess.PIPE, text=True)

    def traffic(kinds, senders=HOSTS, speed=1000):
        """{(receiver, sender, kind): frames in a second}; all kinds of a sender together are its kind "all\""""
        numbers, at = [KINDS.index(k) for k in kinds], time.time() + 0.6
        ps = {n: start(f"h{n}", TRAFFIC, n, json.dumps(numbers if n in senders else []), at, speed) for n in HOSTS}
        got = {n: json.loads(p.communicate()[0]) for n, p in ps.items()}
        out = {(r, s, KINDS[k]): got[r].get(f"{k} {s}", 0) for r in HOSTS for s in senders if s != r for k in numbers}
        return {**out, **{(r, s, "all"): sum(v for (r2, s2, _), v in out.items() if (r2, s2) == (r, s)) for r in HOSTS for s in senders if s != r}}

    def about(n, want):
        return 0.85 * want <= n <= 1.15 * want

    def at_once(no_loss=False):
        """How many of h2's 80 frames at once get to h4, and in how many ms, from before the first is sent until the last is read:
        the limit lets more in meanwhile, so it is no less than that took, however busy the machine is. Tried again when it is
        long, or when some get lost that shouldn't, since Open vSwitch may not take them in time then"""
        for _ in range(8):
            p = start("h4", AT_ONCE, "receive")
            p.stdout.readline()
            first = float(start("h2", AT_ONCE, "send").communicate()[0])
            n, last = map(float, p.communicate()[0].split())
            ms = (last - first) * 1000
            if n == 80 if no_loss else n >= 43 and ms < 5:
                break
            time.sleep(0.5)		# until there is room for 64 KB again
        return int(n), ms

    try:
        net.start(ready=PROMPT)
        fw = fwcli.FwCli(fwcli.console_sender(net.labs["s"].console))
        time.sleep(1)

        fw.config("storm 1 bcast 100 pps", "storm 2 umcast 1000 kbps", "storm 3 ucast 50 pps", "storm 4 mcast 200 pps")
        # the group 01:00:5e:01:02:03 into the address table, for port 1: by its MAC, so the chip has to look it up by that,
        # and not by an IP address (L2_CTRL's bit 3). IGMP snooping is off
        l2_ctrl = int(re.search(r"0x([0-9a-f]{8})", fw.send("regget 5350"))[1], 16) & ~8
        for reg, v in ((0x5350, l2_ctrl), (0x5cb8, 0x5e010203), (0x5cbc, (1 << phys[1] & 3) << 30 | 1 << 29 | 1 << 16 | 0x0100), (0x5cc0, 1 << phys[1] >> 2), (0x5cac, 4 << 8 | 3)):
            fw.send(f"regset {reg:04x} {v:08x}")
        got = traffic(("broadcast", "multicast", "unknown", "known", "group"))
        limited = {(1, "broadcast"): 100, (2, "multicast"): 125, (3, "unknown"): 50, (4, "group"): 200}
        for (s, kind), rate in limited.items():
            seen = {r: got[r, s, kind] for r in ((1,) if kind == "group" else HOSTS) if r != s}
            check(all(about(n, rate) for n in seen.values()), f"h{s}'s {kind} frames, 1,000 a second, limited to {rate}: {seen}")
        free = {(r, s, kind): n for (r, s, kind), n in got.items() if (s, kind) not in limited and kind in ("broadcast", "multicast", "unknown")
                or kind == "known" and r == (1 if s == 4 else 4) or kind == "group" and r == 1 and s != 4}
        check(len(free) == 33 and min(free.values()) > 500, f"all others get through: the fewest {min(free.items(), key=lambda x: x[1])}")
        stray = {k: n for k, n in got.items() if k[2] == "known" and k[0] != (1 if k[1] == 4 else 4) or k[2] == "group" and k[0] != 1}
        check(not any(stray.values()), f"and none gets where it shouldn't {sum(stray.values())}")

        fw.config("storm 4 mcast 80000 kbps")
        n = traffic(("group",), senders=(4,), speed=20000)[1, 4, "group"]
        check(3000 < n < 11500, f"h4's group frames as fast as it can, limited to 80 Mbit/s: {n} a second get to h1, 10,000 are that")

        fw.config("storm 1 bcast off", "storm 2 umcast off", "storm 3 ucast off", "storm 4 mcast off",
                  "bw in 1 1000", "bw in 2 0400", "bw in 2 drop", "bw out 3 0200")
        got = traffic(("broadcast", "known", "ARP request", "ARP reply"), senders=(1, 2))
        for s, rate, how in (1, 4096, "with flow control"), (2, 1024, "with drop"):
            n = got[4, s, "all"] - got[4, s, "ARP request"]
            check(about(n, rate / 8), f"port {s} takes in {rate} kbit/s {how}: {n} frames a second of h{s}'s get to h4, {rate // 8} are that")
        seen = [got[4, s, "ARP request"] for s in (1, 2)]
        check(min(seen) > 500, f"but its ARP requests get in, whatever the rate {seen}")
        n = sum(got[3, s, "all"] for s in (1, 2))
        check(about(n, 64), f"port 3 sends out 512 kbit/s: {n} frames a second get to h3, 64 are that")

        fw.config("bw in 1 off", "bw out 3 off")
        for rate in 1024, 5120, 20480:
            fw.config(f"bw in 2 {rate:04x}", "bw in 2 drop")
            time.sleep(0.8)
            n, ms = at_once()
            check(43 <= n <= 45 + ms * rate / 12000, f"port 2 takes in {rate} kbit/s and drops the rest: of 80 frames of 1,500 bytes at once {n} get in, 43 are 64 KB")
        fw.config("bw in 2 1400")		# flow control goes on with it
        time.sleep(0.8)
        n, _ = at_once(no_loss=True)
        check(n == 80, f"5120 kbit/s with flow control, which a switch loses none by: of the 80 {n} get in")

        fw.config("bw in 2 off", "bw out 3 0200", "lag 1 3 4")
        got = traffic(("many",), senders=(1,))
        n, other = got[3, 1, "all"], got[4, 1, "all"]
        check(about(n, 64) and 200 < other < 900 and got[2, 1, "all"] > 500,
              f"ports 3 and 4 a LAG: port 3 sends out {n} a second of h1's broadcasts, port 4 its share, {other}, and port 2 all {got[2, 1, 'all']}")

        fw.config("lag 1 d", "bw out 3 off")
        got = traffic(("broadcast", "multicast", "unknown"))
        check(min(n for (r, s, k), n in got.items()) > 500, f"all limits off: everything gets through, the fewest {min(got.items(), key=lambda x: x[1])}")

        fw.config("bw in 1 1000", "bw in 3 0100", "bw in 3 drop")
        receivers = {}
        for frm, to in (1, 2), (3, 4):
            receivers[frm] = start(f"h{to}", RECEIVE)
            receivers[frm].stdout.readline()
        senders = [start(f"h{frm}", SEND, f"192.168.2.1{to}") for frm, to in ((1, 2), (3, 4))]
        for frm, rate, chip in (1, 4096, " (3920 on a switch)"), (3, 256, ""):
            n = float(receivers[frm].communicate()[0])
            check(0.6 * rate < n < 1.1 * rate, f"TCP into port {frm}, limited to {rate} kbit/s: {n:.0f} get through{chip}")
        for p in senders:
            p.wait(10)
    finally:
        net.stop()
    print("test_limits: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""test_limits.py - what a port takes in and sends out at most, and storm control: the firmware's settings hold.

    net/test_limits.py IMAGE [--rtlsim build/rtlsim]

One switch, hosts h1 to h4 on its front ports 1 to 4 (tools/rtlswitch.py Net),
the limits set in the firmware's CLI (lib/fwcli.py). Every host sends several
kinds of frames at the same time, 250 of each a second, and counts for a
second what comes from the others. So each count shows a limit, or that there
is none for that kind, that port or that other end. What has no limit shows
something else as well: when some of it is lost, or it comes in gaps, the
machine was too busy, and the measurement is made anew.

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
import waits
from waits import settled

SW_IP = "192.168.2.2"
HOSTS = (1, 2, 3, 4)			# and front ports
SIZE = 1000				# a frame's bytes, without its check sequence: 125 a second are 1 Mbit/s
KINDS = ("broadcast", "multicast", "unknown", "known", "group", "ARP request", "ARP reply", "many")
failures = 0
# In a host's namespace, from a time on that stdin tells, for 2.2 s: sends SPEED frames a second of each kind, and counts by
# kind and sender what comes in the second that begins a second later, when every bucket is empty; and in how many of the 200
# hundredths of a second up to its end there was one. The source address has the kind and the sender; an address of its own
# is where "known" frames go, to h4, or from there to h1. "many" are broadcasts from 32 senders. A frame's EtherType is one
# for local use
TRAFFIC = """
import json, os, socket, struct, sys, time
me, kinds, speed = int(sys.argv[1]), json.loads(sys.argv[2]), int(sys.argv[3])
def src(host, kind, n=0): return bytes((2, 0xee, 0, kind, host, n))
def arp(op): return b"\\x08\\x06\\0\\x01\\x08\\0\\x06\\x04\\0" + bytes((op,)) + bytes(6) + bytes((10, 9, 9, me)) + bytes(6) + bytes((10, 9, 9, 99))
TO = {0: b"\\xff" * 6, 1: bytes((3, 0, 0, 0, 0, 1)), 2: bytes((2, 0xdd, 0, 0, 0, 1)), 3: src(1 if me == 4 else 4, 99),
      4: b"\\x01\\x00\\x5e\\x01\\x02\\x03", 5: b"\\xff" * 6, 6: b"\\xff" * 6, 7: b"\\xff" * 6}
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.setsockopt(socket.SOL_SOCKET, 33, 1 << 24)	# SO_RCVBUFFORCE
s.setsockopt(socket.SOL_SOCKET, 29, 1)		# SO_TIMESTAMP: when a frame came, not when it is read
s.bind(("eth0", 3))
s.send(TO[0] + src(me, 99) + b"\\x88\\xb6" + bytes(46))
print("ready", flush=True)
start = float(sys.stdin.readline())
if os.fork() == 0:
    tail = {k: ({5: arp(1), 6: arp(2)}.get(k, b"\\x88\\xb6")).ljust(%d - 12, b"\\0") for k in kinds}
    i = 0
    while (late := time.time() - start) < 2.2:
        if late * speed < i:
            time.sleep(0.001)
            continue
        for k in kinds:
            s.send(TO[k] + src(me, k, i %% 32 if k == 7 else 0) + tail[k])
        i += 1
    os._exit(0)
got = {}
s.settimeout(0.1)
while True:
    try:
        f, ((_, _, at), *_), _, (_, _, how, _, _) = s.recvmsg(64, 64)
    except TimeoutError:
        if time.time() > start + 2.1:
            break
        continue
    at = struct.unpack("qq", at)
    if (at := at[0] - start + at[1] / 1e6) >= 2:
        break
    if how != 4 and f[6:9] == b"\\x02\\xee\\0" and at >= 0:	# not one that this host sends
        k = got.setdefault(f"{f[9]} {f[10]}", [0, set()])
        k[0] += at >= 1
        k[1].add(int(at * 100))
print(json.dumps({k: (n, len(when)) for k, (n, when) in got.items()}))
""" % SIZE
# 80 frames of 1,500 bytes, as fast as they go, about what Open vSwitch's socket for a port can hold, and the time before the
# first; and at another host how many came in, and the time after the last
AT_ONCE = """
import socket, struct, sys, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x88b7))
s.setsockopt(socket.SOL_SOCKET, 29, 1)		# SO_TIMESTAMP
s.bind(("eth0", 0x88b7))
if sys.argv[1] == "send":
    print(time.time(), flush=True)
    for _ in range(80):
        s.send(b"\\xff" * 6 + bytes((2, 0xee, 0, 8, 0, 1)) + b"\\x88\\xb7" + bytes(1486))
    sys.exit()
s.settimeout(int(sys.argv[2]))
print("ready", flush=True)
n = last = 0
try:
    while True:
        last = struct.unpack("qq", s.recvmsg(64, 64)[1][0][2])
        n += 1
        s.settimeout(1)
except TimeoutError:
    print(n, last and last[0] + last[1] / 1e6)
"""
# 5 s of TCP: how much got through in the last 4
RECEIVE = """
import socket, sys, time
s = socket.create_server(("", 5001))
s.settimeout(60)
print("ready", flush=True)
try:
    c, _ = s.accept()
except TimeoutError:
    sys.exit(print(0))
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
s = socket.create_connection((sys.argv[1], 5001), 60)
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
    patience = 120		# s, for a time when the machine isn't too busy

    def start(host, script, *args):
        return subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", net.host_ns(host), sys.executable, "-c", script, *map(str, args)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def config(*old):
        fw.config(*old)
        settled(net.labs["s"], net.host_ns("h1"), SW_IP)

    def traffic(kinds, free, senders=HOSTS, speed=250, lost=0.05):
        """{(receiver, sender, kind): frames in a second}; all kinds of a sender together are its kind "all". Those that are
        free of a limit show whether the machine loses more than this part of them, or stood still for more than a few
        hundredths of a second: then once more"""
        nonlocal patience
        numbers, end = [KINDS.index(k) for k in kinds], time.monotonic() + patience
        while True:
            ps = {n: start(f"h{n}", TRAFFIC, n, json.dumps(numbers if n in senders else []), speed) for n in HOSTS}
            for p in ps.values():
                p.stdout.readline()
            at = time.time() + 0.1
            for p in ps.values():
                p.stdin.write(f"{at}\n")
                p.stdin.flush()
            got = {n: json.loads(p.communicate()[0]) for n, p in ps.items()}
            both = {(r, s, KINDS[k]): got[r].get(f"{k} {s}", (0, 0)) for r in HOSTS for s in senders if s != r for k in numbers}
            if all(n >= (1 - lost) * speed and when >= 192 for n, when in (both[x] for x in free)):
                break
            if time.monotonic() > end:
                patience = 10
                break
        out = {x: n for x, (n, _) in both.items()}
        return {**out, **{(r, s, "all"): sum(v for (r2, s2, _), v in out.items() if (r2, s2) == (r, s)) for r in HOSTS for s in senders if s != r}}

    def about(n, want):
        return 0.85 * want <= n <= 1.15 * want

    def at_once(no_loss=False):
        """How many of h2's 80 frames at once get to h4, and in how many ms, from before the first is sent until the last is
        there: the limit lets more in meanwhile, so it is no less than that took, however busy the machine is. Tried again when
        it is long, or when some get lost that shouldn't, since Open vSwitch may not take them in time then; not when none come"""
        for _ in range(20):
            p = start("h4", AT_ONCE, "receive", 6 if waits.given_up else 60)
            p.stdout.readline()
            first = float(start("h2", AT_ONCE, "send").communicate()[0])
            n, last = map(float, p.communicate()[0].split())
            ms = (last - first) * 1000
            waits.given_up |= not n
            if not n or (n == 80 if no_loss else n >= 43 and ms < 5):
                break
            time.sleep(0.5)		# until there is room for 64 KB again
        return int(n), ms

    def tcp(limits):
        """{(from, to): kbit/s that get through}, all at the same time"""
        receivers = {ends: start(f"h{ends[1]}", RECEIVE) for ends in limits}
        for p in receivers.values():
            p.stdout.readline()
        senders = [start(f"h{frm}", SEND, f"192.168.2.1{to}") for frm, to in limits]
        got = {ends: float(p.communicate()[0]) for ends, p in receivers.items()}
        for p in senders:
            p.communicate()
        return got

    try:
        net.start(ready=PROMPT)
        fw = fwcli.FwCli(fwcli.console_sender(net.labs["s"].console))
        fw.config(f"ip {SW_IP}")
        for n in HOSTS:
            settled(net.labs["s"], net.host_ns(f"h{n}"), SW_IP)

        fw.config("storm 1 bcast 50 pps", "storm 2 umcast 500 kbps", "storm 3 ucast 25 pps", "storm 4 mcast 100 pps")
        # the group 01:00:5e:01:02:03 into the address table, for port 1: by its MAC, so the chip has to look it up by that,
        # and not by an IP address (L2_CTRL's bit 3). IGMP snooping is off
        l2_ctrl = int(re.search(r"0x([0-9a-f]{8})", fw.send("regget 5350"))[1], 16) & ~8
        for reg, v in ((0x5350, l2_ctrl), (0x5cb8, 0x5e010203), (0x5cbc, (1 << phys[1] & 3) << 30 | 1 << 29 | 1 << 16 | 0x0100), (0x5cc0, 1 << phys[1] >> 2), (0x5cac, 4 << 8 | 3)):
            fw.send(f"regset {reg:04x} {v:08x}")
        settled(net.labs["s"], net.host_ns("h1"), SW_IP)
        limited = {(1, "broadcast"): 50, (2, "multicast"): 62, (3, "unknown"): 25, (4, "group"): 100}
        kinds = "broadcast", "multicast", "unknown", "known", "group"
        free = {(r, s, kind) for r in HOSTS for s in HOSTS for kind in kinds if s != r and (s, kind) not in limited
                and r in {"known": [1 if s == 4 else 4], "group": [1]}.get(kind, HOSTS)}
        got = traffic(kinds, free)
        for (s, kind), rate in limited.items():
            seen = {r: got[r, s, kind] for r in ((1,) if kind == "group" else HOSTS) if r != s}
            check(all(about(n, rate) for n in seen.values()), f"h{s}'s {kind} frames, 250 a second, limited to {rate}: {seen}")
        least = min(free, key=got.get)
        check(len(free) == 33 and got[least] > 125, f"all others get through: the fewest {least, got[least]}")
        stray = {k: n for k, n in got.items() if k[2] == "known" and k[0] != (1 if k[1] == 4 else 4) or k[2] == "group" and k[0] != 1}
        check(not any(stray.values()), f"and none gets where it shouldn't {sum(stray.values())}")

        config("storm 4 mcast 80000 kbps")
        n = traffic(("group",), [(1, 4, "group")], senders=(4,), speed=20000, lost=1)[1, 4, "group"]
        check(3000 < n < 11500, f"h4's group frames as fast as it can, limited to 80 Mbit/s: {n} a second get to h1, 10,000 are that")

        config("storm 1 bcast off", "storm 2 umcast off", "storm 3 ucast off", "storm 4 mcast off",
               "bw in 1 1000", "bw in 2 0400", "bw in 2 drop", "bw out 3 0200")
        got = traffic(("broadcast", "known", "ARP request", "ARP reply"), [(4, s, "ARP request") for s in (1, 2)], senders=(1, 2))
        for s, rate, how in (1, 4096, "with flow control"), (2, 1024, "with drop"):
            n = got[4, s, "all"] - got[4, s, "ARP request"]
            check(about(n, rate / 8), f"port {s} takes in {rate} kbit/s {how}: {n} frames a second of h{s}'s get to h4, {rate // 8} are that")
        seen = [got[4, s, "ARP request"] for s in (1, 2)]
        check(min(seen) > 125, f"but its ARP requests get in, whatever the rate {seen}")
        n = sum(got[3, s, "all"] for s in (1, 2))
        check(about(n, 64), f"port 3 sends out 512 kbit/s: {n} frames a second get to h3, 64 are that")

        fw.config("bw in 1 off", "bw out 3 off")
        for rate in 1024, 5120, 20480:
            config(f"bw in 2 {rate:04x}", "bw in 2 drop")
            time.sleep(0.6)		# until there is room for 64 KB
            n, ms = at_once()
            check(43 <= n <= 45 + ms * rate / 12000, f"port 2 takes in {rate} kbit/s and drops the rest: of 80 frames of 1,500 bytes at once {n} get in, 43 are 64 KB")
        config("bw in 2 1400")		# flow control goes on with it
        time.sleep(0.6)
        n, _ = at_once(no_loss=True)
        check(n == 80, f"5120 kbit/s with flow control, which a switch loses none by: of the 80 {n} get in")

        config("bw in 2 off", "bw out 3 0200", "lag 1 3 4")
        got = traffic(("many",), [(2, 1, "many")], senders=(1,), speed=500)
        n, other = got[3, 1, "all"], got[4, 1, "all"]
        check(about(n, 64) and 100 < other < 450 and got[2, 1, "all"] > 250,
              f"ports 3 and 4 a LAG: port 3 sends out {n} a second of h1's broadcasts, port 4 its share, {other}, and port 2 all {got[2, 1, 'all']}")

        config("lag 1 d", "bw out 3 off")
        kinds = "broadcast", "multicast", "unknown"
        got = traffic(kinds, [(r, s, kind) for r in HOSTS for s in HOSTS if s != r for kind in kinds])
        check(min(got.values()) > 125, f"all limits off: everything gets through, the fewest {min(got.items(), key=lambda x: x[1])}")

        config("bw in 1 1000", "bw in 3 0100", "bw in 3 drop")
        limits = {(1, 2): 4096, (3, 4): 256}
        # When the machine stood still, TCP is slow for a while. Or it is too fast: what came in the first second is read
        # after it, or the 64 KB that the limit lets in at the start come only then
        for _ in range(5):
            got = tcp(limits)
            held = {ends: 0.6 * rate < got[ends] < 1.1 * rate for ends, rate in limits.items()}
            if not all(got.values()) or all(held.values()):
                break
        for (frm, to), rate in limits.items():
            check(held[frm, to], f"TCP into port {frm}, limited to {rate} kbit/s: {got[frm, to]:.0f} get through{' (3920 on a switch)' if rate == 4096 else ''}")
    finally:
        net.stop()
    print("test_limits: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

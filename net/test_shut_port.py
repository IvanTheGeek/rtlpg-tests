#!/usr/bin/env python3
"""test_shut_port.py - once the switch has shut a port, nothing that comes in there gets through any more.

    net/test_shut_port.py [--rtlsim build/rtlsim]

Hosts 1 and 2 send a broadcast every millisecond, and one of their two ports is shut, as spanning tree does it. Host 3 listens.
Twenty times the switch shuts the open one, opens the other one and sends host 3 a frame. From the first broadcast on that comes by
the opened port, and from that frame on, host 3 hears no more from the port that was shut. On the chip it is shut at once, and
what the switch sends after that is later.
In a ring of switches such a frame has a neighbour open its port. Open vSwitch goes by its old rules for up to 5 ms after it said
that it has the new ones, if others have changed just before. An rtlsim that doesn't wait for that has a loop then, for that time.
So here another port's state changes a millisecond before. On a machine that is far too busy Open vSwitch can be later than anyone
would wait, so two of the twenty times don't count.
The switch runs a few lines of 8051 code and no firmware, so this needs no image. Needs sudo; skipped without it.
"""
import argparse, os, subprocess, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Lab
from waits import until

failures = 0
TIMES, FEW = 20, 2
SWITCH = 9					# in the last byte of a frame's source address; a host has its number there
# in a host's namespace: 1 and 2 send, 3 says when it hears from another one than before: how many frames came from that one, and who it is now
HOST = """
import socket, sys, threading, time
me = int(sys.argv[1])
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x88b5))
s.setsockopt(socket.SOL_SOCKET, 33, 1 << 24)	# SO_RCVBUFFORCE
s.bind(("eth0", 0x88b5 if me == 3 else 0))
def talk():
    at = time.monotonic()
    while True:
        at += 0.001
        time.sleep(max(0, at - time.monotonic()))
        s.send(b"\\xff" * 6 + bytes([2, 0, 0, 0, 0, me]) + b"\\x88\\xb5" + bytes(46))
def hear():
    last = n = 0
    while True:
        whose = s.recv(2048)[11]
        if whose != last:
            print(n, whose, flush=True)
            last, n = whose, 0
        n += 1
threading.Thread(target=hear if me == 3 else talk, daemon=True).start()
sys.stdin.read()
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def mov(sfrs):
    """mov SFR,#value for each"""
    return b"".join(bytes((0x75, s, v)) for s, v in sfrs)


def reg(addr, val):
    """What a firmware does to write a register of the switch"""
    return mov(zip((0xa2, 0xa3, 0xa4, 0xa5, 0xa6, 0xa7, 0xa0), (*addr.to_bytes(2, "big"), *val.to_bytes(4, "big"), 3)))


def states(*fronts):
    """Spanning tree's state of front ports 1 to 4, in one write: 3 forwarding, 1 blocking"""
    return reg(0x5310, 0xf00ff | sum(s << 8 + 2 * i for i, s in enumerate(fronts)))


def program():
    """The switch's image. VLAN 1 on all ports, and port 2 is shut. Then it does for each character that it is sent what there is for it, and
    answers with a dot"""
    frame = b"\xff" * 6 + bytes([2, 0, 0, 0, 0, SWITCH]) + b"\x88\x99\x04\0\0\0\0\x40" + b"\x88\xb5" + bytes(46)	# for front port 3, the chip's 6
    frame = bytes((0, 0, 0, 0, len(frame), 0, 0, 0)) + frame
    send = mov(zip(range(0xb3, 0xb8), (0, 1, 0, 0x80, (len(frame) + 7) // 8))) + reg(0x7850, 1)		# from 0x100 in the CPU's memory to the NIC, and out
    setup = (mov([(0x98, 0x50)]) + b"\x90\x01\x00" + b"".join(bytes((0x74, v, 0xf0, 0xa3)) for v in frame)	# SCON: the UART receives. movx @dptr,a
             + b"".join(reg(0x50c0 + 4 * p, 0x3f8) for p in range(3, 9)) + b"".join(reg(0x4e1c + 4 * i, 0x001001) for i in range(5))	# isolation, PVID
             + reg(0x5cb8, 1 << 25 | 0x1f8 << 10 | 0x3f8) + reg(0x5cac, 1 << 16 | 3 << 8 | 3)		# VLAN 1
             + reg(0x7844, 9) + reg(0x7860, 1) + states(3, 1, 3, 3))		# the NIC
    does = {"a": states(3, 1, 3, 1), "b": states(1, 1, 3, 1) + states(1, 3, 3, 1) + send,		# port 4 changes; 1 is shut, then 2 opened
            "c": states(1, 3, 3, 3), "d": states(3, 1, 3, 3) + send}				# the other way round, and in one write
    loop, table, blocks = len(setup), b"", b""
    for c, code in does.items():
        table += b"\xb4" + c.encode() + b"\x03\x02" + (loop + 10 + 6 * len(does) + 3 + len(blocks)).to_bytes(2, "big")	# cjne a,#c, over the ljmp
        blocks += code + b"\x02" + loop.to_bytes(2, "big")
    return (b"\x00\x40" + setup + mov([(0x99, ord("."))]) + bytes.fromhex("3098fd e599 c298")		# jnb RI,.; mov a,SBUF; clr RI
            + table + b"\x02" + loop.to_bytes(2, "big") + blocks)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("shut_port: no passwordless sudo, skipped")
        return 0
    lab = Lab(None, name=f"u{os.getpid() % 100000}", hosts=dict.fromkeys("123"), rtlsim=a.rtlsim, console=True, stderr=open(os.devnull, "w"))
    lab.image = os.path.join(lab.dir, "program.bin")
    with open(lab.image, "wb") as f:
        f.write(program())
    hosts, heard = [], []		# heard: what host 3 says

    def does(c):
        lab.console.p.stdin.write(c.encode())
        lab.console.p.stdin.flush()
        if not lab.console.expect(b".", 60):
            raise RuntimeError("the switch doesn't answer")

    def swap(what, opened):
        """How many broadcasts host 3 has heard by the other port after the first sign that the switch had shut it"""
        since = len(heard)
        does(what[0])
        time.sleep(0.001)
        does(what[1])
        if not until(lambda: {whose for _, whose in heard[since:]} >= {opened, SWITCH}):
            raise RuntimeError(f"no broadcast by port {opened}, or no frame from the switch")
        time.sleep(0.02)
        new = heard[since:] + [(1, 0)]
        return sum(after[0] for (_, whose), after in zip(new, new[1:]) if whose == 3 - opened)

    try:
        lab.start(attach=False)
        if not lab.console.expect(b".", 60):
            raise RuntimeError("the switch doesn't start")
        lab.attach()
        for front in "312":
            hosts.append(subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", lab.host_ns(front), sys.executable, "-c", HOST, front],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True))
        threading.Thread(target=lambda: heard.extend(tuple(map(int, line.split())) for line in hosts[0].stdout), daemon=True).start()
        until(lambda: heard)
        time.sleep(0.1)
        check([whose for _, whose in heard] == [1], "port 1 is open and port 2 shut: host 3 hears from host 1 alone")
        late = [swap(*(("ab", 2) if n % 2 == 0 else ("cd", 1))) for n in range(TIMES)]
        check(sum(map(bool, late)) <= FEW, f"{TIMES} times the open one is shut and the other one opened: once host 3 has heard from the second, or from the switch, "
              "it hears no more from the first" + (f". It did {sum(map(bool, late))} times, up to {max(late)} broadcasts" if any(late) else ""))
    finally:
        for p in hosts:
            p.stdin.close()
            p.wait()
        lab.stop()
    print(f"test_shut_port: {'ALL PASS' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

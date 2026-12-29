#!/usr/bin/env python3
"""test_random.py - what the firmware makes of the chip's random number.

    net/test_random.py IMAGE [--rtlsim build/rtlsim]

The chip has a random number of 48 bits, and a new one only when the firmware
asks for it. A firmware that forgets to ask takes the last one once more, and
nothing else tells: two logins would get the same ID, and whoever has one of
them is in the other's session.

One switch and a host on its port 1 (tools/rtlswitch.py Net):

- `rnd` prints a new number each time, and the chip has just that one until it
  is asked again;
- every login to the web page gets an ID of its own. It is made of two numbers,
  8 of its 12 characters of one and 4 of the next: they are not of the same;
- every time the switch starts to look for a DHCP server, its request has
  another transaction ID.

Needs sudo; skipped without.
"""
import argparse, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import fwcli  # noqa: E402
import paths  # noqa: E402  (ovs-rtlpg's libraries on sys.path)
import waits  # noqa: E402
from console import DEFAULT_IP, PROMPT, peer_ip  # noqa: E402
from rtlswitch import Net  # noqa: E402

LOW, HIGH = "107c", "1080"
REQUEST = """
import socket
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind(("eth0", 0))
s.settimeout(60)
print("ready", flush=True)
f = b""
while f[12:14] != b"\\x08\\0" or f[23] != 17 or f[36:38] != b"\\0\\x43":	# UDP to a DHCP server
    f = s.recv(2000)
print(f[46:50].hex())
"""
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def swapped(digits):
    """The firmware writes a byte's lower half first"""
    return "".join(digits[i + 1] + digits[i] for i in range(0, len(digits), 2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("random: no passwordless sudo, skipped")
        return 0
    net = Net(a.image, {"switches": {"s": {}}, "hosts": {"A": {"port": "s.1", "ip": "192.168.2.11/24"}}}, a.rtlsim,
              prefix=f"r{os.getpid() % 10000}", stderr=open(os.devnull, "w"))
    try:
        net.start(ready=PROMPT)
        fw = fwcli.FwCli(fwcli.console_sender(net.labs["s"].console))
        ip = fw.read("ip").get("state.mgmt.ip") or DEFAULT_IP
        net.sh("A", "ip", "addr", "add", peer_ip(ip) + "/24", "dev", "eth0")
        waits.settled(net.labs["s"], net.host_ns("A"), ip)

        def chip():
            """The number that the chip has now, as 12 digits"""
            high, low = (re.search(r"VAL: 0x([0-9a-f]{8})", fw.send(f"regget {r}"))[1] for r in (HIGH, LOW))
            return high[4:] + low if high.startswith("0000") else f"{high} {low}"
        rows = [(re.search(r"\b[0-9a-f]{12}\b", fw.send("do sys.rnd" if fw.om else "rnd"))[0], chip(), chip()) for _ in range(5)]
        check(len({r[0] for r in rows}) == 5 and all(len(set(r)) == 1 for r in rows),
              f"rnd 5 times: a new number each time, which the chip has until the next one {rows}")

        ids, left = [], []
        for _ in range(5):
            r = net.sh("A", "curl", "-s", "-o", "/dev/null", "-D", "-", "--max-time", "60", "-d", "pwd=1234", f"http://{ip}/login", timeout=90)
            ids.append(re.search(r"session=([0-9a-f]+)", r.stdout)[1])
            left.append(swapped(chip()[4:8]))
        check(len(set(ids)) == 5 and all(len(i) == 12 for i in ids), f"5 logins: each has an ID of its own {ids}")
        check([i[8:] for i in ids] == left and all(i[:4] != i[8:] for i in ids), f"... made of two numbers, and the chip still has the second one {left}")

        got = []
        for _ in range(3):
            listening = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", net.host_ns("A"), sys.executable, "-c", REQUEST], stdout=subprocess.PIPE, text=True)
            listening.stdout.readline()
            fw.config("ip dhcp")
            got.append((listening.communicate()[0].strip(), chip()[4:]))
            fw.config(f"ip {ip}")
        check(len({x for x, _ in got}) == 3 and all(x == n for x, n in got), f"3 times DHCP: each request has a transaction ID of its own, the chip's number {got}")
    finally:
        net.stop()
    print("test_random: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""test_linux_bridge.py - the Linux bridge that the firmware's multicast is
compared with (linux_bridge.py) lets frames through as soon as it is there.

    net/test_linux_bridge.py

The kernel looks at links that came up once a second, but for those that it
takes as urgent, and opens a bridge's port only then. A veth pair whose ends
have the same number, each in its own network namespace, isn't urgent, and the
first one of a new namespace is such a pair. So this makes each bridge in a new
namespace, one right after the other, and sends a frame at once: every other
computer has to get it. No firmware and no simulator. Needs root (re-runs
itself with sudo); skipped without it.
"""
import os, socket, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from linux_bridge import LinuxBridge

NICS = ["lbA", "lbB", "lbC", "lbD"]
TYPE = 0x88b5			# for experiments
BRIDGES = 6


def heard():
	"""Who gets a broadcast that the first computer sends when the bridge is there"""
	br = LinuxBridge(NICS, ns="lbtest")
	try:
		s = {n: socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(TYPE)) for n in NICS}
		for n in NICS:
			s[n].bind((n, TYPE))
			s[n].settimeout(0.5)
		s[NICS[0]].send(b"\xff" * 6 + bytes.fromhex("020000000b01") + TYPE.to_bytes(2, "big") + b"rtlsim" + b"\0" * 40)
		got = []
		for n in NICS[1:]:
			try:
				s[n].recv(2048)
				got.append(n)
			except OSError:
				pass
		return got
	finally:
		br.stop()


def main():
	if os.geteuid():
		if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
			print("linux_bridge: no passwordless sudo, skipped")
			return 0
		return subprocess.run(["sudo", "-n", sys.executable, *sys.argv]).returncode
	if sys.argv[1:] == ["one"]:		# in a namespace of its own
		print(*heard())
		return 0
	os.environ["PATH"] += ":/usr/sbin:/sbin"
	fails = 0
	for k in range(BRIDGES):
		r = subprocess.run(["unshare", "--net", sys.executable, __file__, "one"], capture_output=True, text=True)
		ok = r.stdout.split() == NICS[1:]
		fails += not ok
		print(("PASS  " if ok else "FAIL  ") + f"bridge {k + 1} of {BRIDGES}: a frame sent at once reaches "
		      f"{r.stdout.strip() or 'nobody'}{'' if ok else ', not ' + ' '.join(NICS[1:])} {r.stderr.strip()[-200:]}".rstrip())
	print(f"test_linux_bridge: {'ALL PASS' if not fails else f'{fails} FAILED'}")
	return 1 if fails else 0


if __name__ == "__main__":
	sys.exit(main())

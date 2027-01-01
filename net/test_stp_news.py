#!/usr/bin/env python3
"""test_stp_news.py - a switch passes spanning tree's news on at once, what it may not say yet in the next second, and old news
not at all.

    net/test_stp_news.py IMAGE [--rtlsim build/rtlsim]

One switch with spanning tree on. It sends a BPDU every 8 seconds. Host h1, on front port 1, speaks for a
bridge on the way to the root, which says it again when the switch says something worse. h2, on front port 2, speaks for one that
hears what the switch says, and agrees to it.
- The way to the root gets longer, and shorter. There is a better root. The switch gets a better priority than that, so it is
  the root itself, and then its old one back. h1's cable is pulled. By the standard (IEEE 802.1D-2004) the switch says each of
  these at once. RTLPlayground's firmware of 2026-12-29 says it with its next regular BPDU. In a ring the others go by the
  old news until then.
- The same news again isn't passed on, and with nothing new the regular BPDUs go on.
- With `stp txhold 1` a port may send one BPDU a second: 40 proposals, each with a shorter way, get no more answers than that.
  Then h1 makes another one, and the next as soon as it has its answer. The answer to that one, and its news for h2, come in the
  next second. With that firmware both wait for the next regular BPDU.
- h1 says once that its way got longer, and nothing more until it is asked. This may be old news, of a root that is gone, on its way
  round a ring. So the switch asks first: it says that it is the root itself, and h2 hears of the longer way when h1 has said it
  again. RTLPlayground's firmware of 2026-12-29 passes it on without that.
- h2 has a better root, and a moment later no more. What h1 said before is void by then, by the standard, since the switch had
  better news for h1. So the switch asks h1 again. That firmware goes by it for as long as a BPDU counts, 24 seconds here.
- h1 says that the way to some computer has changed, so that the others forget where they learned it, and a second later that one has
  changed again. h2 hears of each at once. The standard's switch says the second one with its next regular BPDU, if at all.
- h1 is the root itself, and then gets a worse priority than the switch's. h2 knew another way to h1, and goes on about the old
  priority, as a bridge of Open vSwitch does. h1 knows better, so the switch doesn't tell h1 of its old one. RTLPlayground's firmware
  of 2026-12-29 does, and so the old news goes round a ring.
- h1 is on the way to the root again. Then it says that its own way is by the switch. So what it said before is void, and the switch is
  the root itself. That firmware goes by it for 24 seconds more.
The changes begin right after a regular BPDU, so whoever waits for the next one needs more than 4 seconds.
Needs sudo; skipped without it.
"""
import argparse, os, subprocess, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tools"))
from rtlswitch import Lab
import fwcli
from console import PROMPT, boot_mac
from waits import until

failures = 0
SWITCH, HOSTS = "192.168.2.2", {"1": "192.168.2.11/24", "2": "192.168.2.12/24"}
ROOT, BETTER, BEST = "400002eeeeee0000", "200002eeeeee0002", "000002eeeeee0003"	# a priority and an address each
BRIDGE = {"1": "600002eeeeee0001", "2": "900002eeeeee0004"}		# the hosts' own
CHANGE, PROPOSAL, AGREEMENT, DESIGNATED = 0x01, 0x02, 0x40, 0x0c	# in a BPDU's flags; the last is what a port says that isn't on the way to the root
ROOT_PORT = 0x08			# ... and this is what one says that is
HELLO, SOON = 8, 4				# seconds
SPARE = 7			# BPDUs: 6 are left from before the limit, and the last second has only begun
# in a host's namespace: a line in is a frame to send. A line out for each BPDU that comes: when, its flags, root and cost
WIRE = """
import socket, sys, threading, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind(("eth0", 3))
def hear():
    while True:
        try:
            f, a = s.recvfrom(2048)
        except OSError:		# the cable is out
            return
        # what the switch says, and not the other host, whose BPDUs an rtlsim without trap-reserved-frames passes on
        if a[2] != socket.PACKET_OUTGOING and f[:6].hex() == "0180c2000000" and f[6:9].hex() != "02eeee":
            print(time.monotonic(), f[21], f[22:30].hex(), int.from_bytes(f[30:34], "big"), flush=True)
threading.Thread(target=hear, daemon=True).start()
print("ready", flush=True)
for line in sys.stdin:
    s.send(bytes.fromhex(line))
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


class Host:
    def __init__(self, lab, front):
        self.p = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", lab.host_ns(front), sys.executable, "-c", WIRE],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.p.stdout.readline()
        self.bridge, self.agrees = BRIDGE[front], front == "2"
        self.heard, self.word = [], None		# heard: when, flags, root, cost. word: what it said last
        threading.Thread(target=self.hear, daemon=True).start()

    def hear(self):
        for line in self.p.stdout:
            when, flags, root, cost = line.split()
            flags, cost = int(flags), int(cost)
            self.heard.append((float(when), flags, root, cost))
            if self.word and flags & DESIGNATED == DESIGNATED and (root, cost) > self.word[:2]:
                self.says(*self.word)
            elif self.agrees and flags & PROPOSAL:
                self.send(root, cost, AGREEMENT, ROOT_PORT)

    def says(self, root, cost, flags=0):
        self.word = root, cost, flags
        self.send(root, cost, flags)

    def send(self, root, cost, flags, role=DESIGNATED):
        """A BPDU of a bridge that is so far from that root. It counts for three times the 8 s that it names"""
        b = "424203" "0000" "02" "02" f"{0x30 | role | flags:02x}{root}{cost:08x}{self.bridge}" "8001" "0000" "1400" "0800" "0f00" "00"
        print(f"0180c2000000{self.bridge[4:]}{len(b) // 2:04x}{b}".ljust(120, "0"), file=self.p.stdin, flush=True)

    def hears(self, root, cost, flags=0, since=0):
        """When it has heard a BPDU with these after its first `since`, or None"""
        return next((when for when, f, r, c in self.heard[since:] if (r, c) == (root, cost) and f & flags == flags), None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("stp_news: no passwordless sudo, skipped")
        return 0
    lab = Lab(a.image, name=f"w{os.getpid() % 100000}", hosts=HOSTS, rtlsim=a.rtlsim, console=True, stderr=open(os.devnull, "w"))
    hosts = {}

    def news(what, change, root, cost, flags=0):
        """How soon h2 hears of a change"""
        since, begun = len(hosts["2"].heard), time.monotonic()
        change()
        when = until(lambda: hosts["2"].hears(root, cost, flags, since), HELLO + SOON)
        check(when and when - begun < SOON, f"{what}: h2 hears of it " + (f"after {when - begun:.1f} s" if when else f"not within {HELLO + SOON} s"))

    try:
        lab.start(attach=False)
        if not lab.console.expect(PROMPT, 60):
            raise RuntimeError("no prompt")
        fw, mac = fwcli.FwCli(fwcli.console_sender(lab.console)), boot_mac(lab.console).replace(":", "")
        fw.config(f"ip {SWITCH}", f"stp hello {HELLO}", "stp on")
        lab.attach()
        hosts.update({f: Host(lab, f) for f in HOSTS})
        h1, h2 = hosts["1"], hosts["2"]

        def passed_on():
            h1.says(ROOT, 0)
            time.sleep(1)		# one a second
            return any(root == ROOT for _, _, root, _ in h2.heard)
        check(until(passed_on), "the switch takes h1 for a bridge on the way to the root, and says so to h2")
        if failures:
            return 1
        since = len(h2.heard)
        until(lambda: len(h2.heard) > since + 1)
        regular = [when for when, *_ in h2.heard[since:]]
        apart = regular[1] - regular[0] if len(regular) > 1 else 0
        check(apart > SOON, f"with nothing new, h2 hears the switch again after {apart:.1f} s" if apart else "with nothing new, h2 hears the switch no more")
        port = h2.heard[-1][3]		# what the way through port 1 costs
        news("a longer way to the root", lambda: h1.says(ROOT, 100000), ROOT, port + 100000)
        for _ in range(3):
            h1.says(ROOT, 100000)
            time.sleep(0.2)		# a few turns of the firmware's
        news("a shorter one", lambda: h1.says(ROOT, 50), ROOT, port + 50)
        same = sum((root, cost) == (ROOT, port + 100000) for _, _, root, cost in h2.heard)
        check(same <= 2, f"h1 said the longer way three times more: h2 heard it {same} times, the switch's regular BPDU among them if it was due")
        news("a better root", lambda: h1.says(BETTER, 50), BETTER, port + 50)
        news("the switch has the best priority", lambda: fw.config("stp prio 0"), "0000" + mac, 0)
        news("it has its old one back", lambda: fw.config("stp prio 8"), BETTER, port + 50)

        def asks_first(what, change, cost):
            """Whether the switch passes on what h1 says of the root, or said, only when it has asked and h1 has said it again"""
            h1.word, since, before = None, len(h2.heard), len(h1.heard)
            change()
            asked = until(lambda: h1.hears("8000" + mac, 0, DESIGNATED, before))
            again = time.monotonic()
            h1.says(BETTER, cost)
            when = until(lambda: h2.hears(BETTER, port + cost, 0, since))
            check(asked and when and when > again, f"{what}: the switch " + ("asks h1" if asked else "doesn't ask h1") + ", and h2 hears of the way " +
                  ("never" if not when else "when h1 has said it again" if when > again else "before h1 has said it again"))

        def longer():
            h1.says(BETTER, 100000)
            h1.word = None		# no answer by itself

        def better_for_a_moment():
            h2.says(BEST, 10)
            until(lambda: h1.hears(BEST, port + 10))
            h2.says(h2.bridge, 0)
        asks_first("the way gets longer", longer, 100000)
        news("a shorter one again", lambda: h1.says(BETTER, 50), BETTER, port + 50)
        since = len(h2.heard)
        until(lambda: len(h2.heard) > since)		# a regular BPDU, so the next one is far off
        for what in "the way to a computer has changed", "and again a second later":
            news(what, lambda: h1.send(BETTER, 50, CHANGE), BETTER, port + 50, CHANGE)
            time.sleep(1)

        asks_first("h2 had a better root for a moment", better_for_a_moment, 50)

        own, worse = (prio + h1.bridge[4:] for prio in ("2000", "e000"))
        h1.bridge = own
        news("h1 is the root itself", lambda: h1.says(own, 0), own, port)
        h2.says(own, port + 30000)
        since, h1.bridge = len(h1.heard), worse
        news("h1 gets a worse priority, and the switch is the root", lambda: h1.says(worse, 0), "8000" + mac, 0)
        time.sleep(2)
        told = sum(root == own for _, _, root, _ in h1.heard[since:])
        check(not told, f"h2 goes on about the old one: h1 hears of it {told} times")
        h2.says(h2.bridge, 0)

        def by_the_switch():
            h1.word = None
            h1.send("8000" + mac, port, 0, ROOT_PORT)
        h1.bridge = BRIDGE["1"]
        news("h1 is on the way to the better root again", lambda: h1.says(BETTER, 50), BETTER, port + 50)
        news("h1 goes by way of the switch, which is the root", by_the_switch, "8000" + mac, 0)

        fw.config("stp txhold 1")
        since, begun = len(h1.heard), time.monotonic()
        for cost in range(49, 9, -1):
            h1.says(BETTER, cost, PROPOSAL)
            time.sleep(0.1)
        last = until(lambda: h1.hears(BETTER, port + 10, AGREEMENT, since))
        got, seconds = len(h1.heard) - since, time.monotonic() - begun
        check(last and got <= seconds + SPARE, f"one BPDU a second: 40 proposals within {seconds:.1f} s get {got} answers")
        answers, told = [], []
        for cost in 8, 4:
            h1.says(BETTER, cost, PROPOSAL)
            until(lambda: h1.hears(BETTER, port + cost, AGREEMENT))
            begun = time.monotonic()
            h1.says(BETTER, cost - 1, PROPOSAL)
            for host, flags, took in (h1, AGREEMENT, answers), (h2, 0, told):
                when = until(lambda: host.hears(BETTER, port + cost - 1, flags))
                took.append(when - begun if when else 60)
        text = [" and ".join(f"{t:.1f}" for t in took) for took in (answers, told)]
        check(max(answers) < SOON, f"a second proposal within a second gets its answer after {text[0]} s")
        check(max(told) < SOON, f"... and h2 hears its news after {text[1]} s")
        fw.config("stp txhold 6")
        pull = ["sudo", "-n", "ip", "netns", "exec", lab.host_ns("1"), "ip", "link", "set", "eth0", "down"]
        news("h1's cable is pulled", lambda: subprocess.run(pull, check=True), "8000" + mac, 0)
    finally:
        lab.stop()
    print("test_stp_news: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""test_fwcli.py - what fwcli.console_sender() takes for a line's reply:
all up to the first prompt. The firmware prints news of its own, of a link,
a module or spanning tree, whenever there is some: before a reply, in the
middle of the line being typed, or right behind the prompt, where waiting
for another prompt would be in vain.

    python3 lib/test_fwcli.py

No firmware and no rtlsim: a few lines of Python in rtlsim's place say what
the firmware's console says. Exit 0 when every check passes.
"""
import json, os, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fwcli
from console import Console

# In rtlsim's place: --image is a list, for each line typed what comes back, piece by piece
STAND_IN = """import json, os, sys, time
for pieces in json.loads(sys.argv[2]):
    while (c := os.read(0, 1)) != b"\\r":
        if not c:
            sys.exit()
    for p in pieces:
        os.write(1, p.encode())
        time.sleep(0.05)
os.read(0, 1)
"""
NEWS = "\n<new link: 0022220000, was 0002220000>\n"
IP = "ip\nCurrent IP: 192.168.10.247 (static)\n\n> "
CASES = [	# what it is, the line, what comes back, the reply
    ("a reply ends at its prompt", "pvid 2 10", ["pvid 2 10\n\n> "], "pvid 2 10\n\n> "),
    ("a link's news right behind the prompt isn't part of it", "ip", [IP + NEWS], IP),
    ("nor of the next reply", "igmp on", ["igmp on\nigmp_enable called\n\n> "], "igmp on\nigmp_enable called\n\n> "),
    ("news before the reply and in the middle of the typed line", "lacp show", [NEWS + "lac", NEWS + "p show\nLACP off\n\n> "],
     NEWS + "lac" + NEWS + "p show\nLACP off\n\n> "),
    ("a prompt that comes in two pieces", "stp off", ["stp off\nSTP disabled\n\n", "> "], "stp off\nSTP disabled\n\n> "),
    ("the object model's prompt with changes not yet applied", "set port.2.pvid 10", ["set port.2.pvid 10\nok\n\n*> " + NEWS],
     "set port.2.pvid 10\nok\n\n*> "),
    ("the one that waits for a confirm", "apply 60", ["apply 60\nok\n\n[confirm 60] > " + NEWS], "apply 60\nok\n\n[confirm 60] > "),
    ("and both at once", "set port.3.pvid 10", ["set port.3.pvid 10\nok\n\n[confirm 9] *> " + NEWS],
     "set port.3.pvid 10\nok\n\n[confirm 9] *> "),
]
WAIT = 20
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def main():
    with tempfile.TemporaryDirectory(prefix="fwcli-") as d:
        rtlsim = os.path.join(d, "rtlsim")
        with open(rtlsim, "w") as f:
            f.write(f"#!{sys.executable}\n{STAND_IN}")
        os.chmod(rtlsim, 0o755)
        c = Console(rtlsim, json.dumps([pieces for _, _, pieces, _ in CASES]))
        try:
            send, start = fwcli.console_sender(c, WAIT), time.time()
            for what, line, _, reply in CASES:
                got = send(line)
                check(got == reply, what + ("" if got == reply else f": {got!r}"))
            check(time.time() - start < WAIT, "none of them waited for another prompt")
            check(c.log.decode() == "".join("".join(pieces) for _, _, pieces, _ in CASES), "the log has everything, the news too")
        finally:
            c.close()
    print("test_fwcli: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

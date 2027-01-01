#!/usr/bin/env python3
"""test_fwcli.py - the tests' own hand on the firmware's console, fwcli.py:

- What console_sender() takes for a line's reply: all up to the first
  prompt. The firmware prints news of its own, of a link, a module or
  spanning tree, whenever there is some: before a reply, in the middle of the
  line being typed, or right behind the prompt, where waiting for another
  prompt would be in vain.
- What FwCli types for an image with the old commands, and for one with the
  object model.
- That a test ends with an error, which says why, if the firmware doesn't
  answer or refuses a setting, unless it asks takes().

    python3 lib/test_fwcli.py

No firmware and no rtlsim: a few lines of Python in rtlsim's place say what
the firmware's console says. Exit 0 when every check passes.
"""
import json, os, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fwcli
from console import Console

# In rtlsim's place: --image is a list, for each line typed what comes back, piece by piece; null is its end
STAND_IN = """import json, os, sys, time
for pieces in json.loads(sys.argv[2]):
    while (c := os.read(0, 1)) != b"\\r":
        if not c:
            sys.exit()
    for p in pieces:
        if p is None:
            sys.exit()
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

PROBE = "get port.1.pvid"
OLD = {PROBE: "Error: Unknown command\n", "vlan 20 1t 3t": "vlan: 0x0014, members: 0x0250, tagged: 0x0250\n",
       "pvid 2 9999": "Error: pvid <port> <0-4094>\n", "ip": "Current IP: 192.168.10.247 (static)\n"}
NEW = {PROBE: "port.1.pvid 1\nok\n", "set port.2.pvid 9999": "err port.2.pvid: 0-4094\n",
       "get state.mgmt": "state.mgmt.ip 192.168.10.247\nstate.mgmt.netmask 255.255.255.0\nok\n"}
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def error(kind, f, *args):
    """What the error says that f(*args) ends with, "" without one"""
    try:
        f(*args)
    except kind as e:
        return str(e)
    return ""


def image(says, other):
    """FwCli on an image that answers this, or `other` (None: nothing), and the list of what it types from now on"""
    typed = []

    def send(line):
        typed.append(line)
        reply = says.get(line, other)
        return None if reply is None else f"{line}\n{reply}\n> "
    fw = fwcli.FwCli(send)
    typed.clear()
    return fw, typed


def types():
    """What FwCli types, and when it stops"""
    old, typed = image(OLD, "")
    old.config("vlan 20 1t 3t", "pvid 2 10")
    old.cmd("igmp on")
    old.cmd("regget 5310")
    check(not old.om and typed == ["vlan 20 1t 3t", "pvid 2 10", "igmp on", "regget 5310"], f"the old commands: typed as they are {typed}")
    new, typed = image(NEW, "ok\n")
    new.config("vlan 20 1t 3t", "pvid 2 10")
    check(new.om and typed == ["set vlan.20.members 1,3", "set vlan.20.tagged 1,3", "set port.2.pvid 10", "apply"],
          f"the object model: the sets, then one apply {typed}")
    typed.clear()
    new.cmd("igmp on")
    new.cmd("regget 5310")
    check(typed == ["set igmp.enabled on", "apply", "regget 5310"], f"a setting, and a command that both have {typed}")
    ip = [fw.read("ip").get("state.mgmt.ip") for fw in (old, new)]
    check(ip == ["192.168.10.247"] * 2, f"the address, read from either {ip}")

    for name, says, other, first in (("the old commands", OLD, "", "pvid 2 9999"), ("the object model", NEW, "ok\n", "set port.2.pvid 9999")):
        fw, typed = image(says, other)
        why = error(fwcli.Refused, fw.config, "pvid 2 9999", "pvid 3 10")
        check("0-4094" in why and typed == [first], f"{name}: a setting that is refused is an error, and nothing is typed after it {why!r} {typed}")
        check("0-4094" in error(fwcli.Refused, fw.cmd, "pvid 2 9999"), f"{name}: by cmd(), too")
        got = fw.takes("pvid 2 9999"), fw.takes("pvid 2 10")
        check(got == (False, True), f"{name}: takes() says whether it was, and goes on {got}")
        fw, typed = image(says, None)
        why = error(fwcli.NoAnswer, fw.config, "pvid 2 10")
        check("pvid" in why and len(typed) == 1, f"{name}: no answer is an error {why!r} {typed}")
        check("pvid" in error(fwcli.NoAnswer, fw.takes, "pvid 2 10"), f"{name}: for takes(), too")


def main():
    types()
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
        for what, pieces, wait in (("rtlsim ends before the prompt", [NEWS, None], WAIT), ("nothing comes", [], 0.2)):
            c, start = Console(rtlsim, json.dumps([pieces])), time.time()
            try:
                why = error(fwcli.NoAnswer, fwcli.console_sender(c, wait), "stp status")
                check("stp status" in why and repr("".join(pieces[:1])) in why and time.time() - start < WAIT,
                      f"{what}: an error that has the line and what came instead {why!r}")
            finally:
                c.close()
    print("test_fwcli: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

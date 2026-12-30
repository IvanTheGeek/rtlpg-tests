#!/usr/bin/env python3
"""test_mac_boot.py - a saved MAC address must not leave the switch deaf
(logicog/RTLPlayground #818).

    net/test_mac_boot.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

ARP arrives on a front port while the firmware boots, as from a chatty PC.
Before #880 the linker put parse_mac()'s spilled `__bit again` on rx_irq (bit
0x01): a frame latched during the boot (isr_ext1 masks EX1) was lost when the
saved config's `mac` line ran, EX1 never came back, and the switch received
nothing until a reboot. 7957081 and dfe0c1f fail, 6496638 passes.

So: a first boot, to save a MAC on the flash chip, and a second one from that
chip, with an ARP request every 0.1 ms. The switch has to answer a ping then,
from the saved MAC, and once more after that has been changed on the running
switch, with ARP arriving again. The time is the firmware's own (rtlsim
--control), so the frames meet it at the same places in every run, however
busy the machine is.
"""
import argparse, json, os, struct, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(paths.OVS, "tests"))
import fwcli
import test_nic
from console import DEFAULT_IP, SWITCH_INIT, peer_ip
from handmade import ping
from rtlsim_ctl import Sim
from test_nic import PEER_MAC, eth, ip_bytes

PROMPT = r"\n(\[confirm [0-9]+\] )?\*?> "
SAVED, CHANGED = "02:00:00:81:80:98", "02:00:00:81:80:99"
FLASHCFG = os.path.join(paths.OVS, "tools/flashcfg.py")
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


class Switch(Sim):
    """The firmware on a flash chip that is a file, and one computer, at the
    first copper port."""
    def __init__(self, a, chip):
        super().__init__(a.image, board=a.board, flash=chip, rtlsim=a.rtlsim, args=SWITCH_INIT, stderr=subprocess.DEVNULL)
        # front port 1 (rtlsim's default board: the SWTG024AS, physical port 4)
        self.port = next(p["phys"] for p in json.load(open(a.board))["ports"] if "sfp" not in p) if a.board else 4
        self.link(self.port, True)

    def prompt(self, arriving=None):
        """On to the prompt, with this frame arriving every 0.1 ms; returns
        what the console has said."""
        for _ in range(600000 if arriving else 1):
            if arriving:
                self.nic_inject(self.port, arriving)
            if self.run_until_uart(PROMPT, max_ms=0.1 if arriving else 60000) is not None:
                return self.uart_text().replace("\r", "")
        sys.exit("FAIL  the firmware comes to its prompt")

    def boot(self, arriving=None):
        self.prompt(arriving)
        self.run(100)			# the older firmware loses what is typed right at its first prompt

    def type(self, line, arriving=None):
        self.uart_read()
        self.uart_write(line + "\r")
        return self.prompt(arriving)

    def answers_from(self, mac):
        """Whether it answers a ping to this MAC, and from it."""
        test_nic.SWITCH_MAC = bytes.fromhex(mac.replace(":", ""))
        frame, answer = ping()
        self.nic_capture(True)
        for _ in range(1000):		# until what arrived before has left room for it
            if self.nic_inject(self.port, frame):
                break
            self.run(1)
        self.run(1000)
        return any(p == self.port and answer(f) and f[6:12] == test_nic.SWITCH_MAC for _, p, f in self.nic_read())


def save(a, chip):
    """A flash chip with SAVED in the switch's config, the rest as it was.
    test_nic's addresses are this firmware's from here on."""
    with Switch(a, chip) as sw:
        sw.boot()
        fw = fwcli.FwCli(sw.type)
        ip = fw.read("ip").get("state.mgmt.ip") or DEFAULT_IP
        test_nic.SWITCH_IP, test_nic.PEER_IP = ip_bytes(ip), ip_bytes(peer_ip(ip))
        if fw.om:
            fw.config(f"mac {SAVED}")
            return "ok" in sw.type("save")
    # the older firmware's is a list of commands, by now the default one's, where its layout has it
    for layout in "compact", "standard":
        flashcfg = [sys.executable, FLASHCFG, chip, "--layout", layout]
        lines = subprocess.run(flashcfg, capture_output=True, text=True, check=True).stdout.splitlines()
        if lines:
            subprocess.run(flashcfg + [x for l in lines + [f"mac {SAVED}"] for x in ("--set", l)], check=True)
            return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()

    with tempfile.TemporaryDirectory() as d:
        chip = os.path.join(d, "chip.bin")
        check(save(a, chip), "a MAC address saved on the flash chip")
        arp = eth(b"\xff" * 6, 0x0806, struct.pack("!HHBBH6s4s6s4s", 1, 0x0800, 6, 4, 1, PEER_MAC, test_nic.PEER_IP,
                                                  b"\0" * 6, test_nic.SWITCH_IP))
        with Switch(a, chip) as sw:
            sw.boot(arp)
            check(sw.answers_from(SAVED), "a boot from it, with ARP arriving all the while: the switch answers a ping, from that MAC")
            fwcli.FwCli(lambda line: sw.type(line, arp)).config(f"mac {CHANGED}")
            check(sw.answers_from(CHANGED), "another MAC on the running switch, with ARP arriving again: it answers from that one")

    print("test_mac_boot: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

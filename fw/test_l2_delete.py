#!/usr/bin/env python3
"""test_l2_delete.py - the page's button that deletes a learned address deletes that one and no other, in rtlsim --control.

    fw/test_l2_delete.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The page lists the addresses in the chip's table, each with its place there and
a button to delete it. Eight computers talk, and then no more, since the switch
learns a deleted one again at its next word. Two people have the page open, and
both delete the same one:
- the first time it goes, and all others stay;
- the second time nothing is at that place. The chip then answers a search with
  the next address in its table, and that one has to stay. An address that has
  aged out since the page was loaded is the same to the switch;
- the next one goes by its own button, and the switch's own address by none;
- they talk again, and the switch knows all eight.
An object-model image has the button as a command, do l2.delete.
"""
import argparse, json, os, re, sys
from test_port_status import Bench, PROMPT, fwcli, paths
from test_page import Web

SILENT = {f"02:00:00:00:00:{h:02x}" for h in range(0x11, 0x19)}
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    ports = json.load(open(a.board or os.path.join(paths.OVS, "boards/swgt024_v2_0_unmanaged.json")))["ports"]	# rtlsim's default
    at, theirs = [p["phys"] for p in ports if "sfp" not in p][:2]
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim)
    try:
        b.wait_uart(PROMPT, 30_000_000)
        b.advance(b.now + 10_000)
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 3_000_000)[1], a.board)
        for p in (at, theirs):
            b.link(p, True)
        b.advance(b.now + 1_500_000)
        web = None if fw.om else Web(b, at, re.search(r"Current IP: ([\d.]+)", fw.send("ip"))[1])

        def talk(macs):
            for m in sorted(macs):
                b.sim.nic_inject(theirs, b"\xff" * 6 + bytes.fromhex(m.replace(":", "")) + b"\x88\xb5" + bytes(46))
            b.advance(b.now + 50_000)

        def table():
            """{address: its place}, as the page lists them"""
            if fw.om:
                return {v.lower(): int(k.split(".")[2]) for k, v in fw.get("state.l2").items() if k.endswith(".mac")}
            return {e["mac"].lower(): int(e["idx"], 16) for e in json.loads(web.ask("GET", "/l2.json?idx=0")[2])}

        def press(place, goes, msg):
            """The button for that place: this address goes, or none, and the switch says so"""
            before = table()
            if fw.om:
                said = "err" not in fw.send(f"do l2.delete {place}")
            else:
                said = json.loads(web.ask("GET", f"/l2_del.json?idx={place}")[2])["result"] == 1
            gone = before.keys() - table().keys()
            check(said == bool(goes) and gone == goes, f"{msg} (gone: {sorted(gone) or 'none'}, and it says {'deleted' if said else 'not deleted'})")

        talk(SILENT)
        first = table()
        own = first.keys() - SILENT - ({web.host.mac.hex(":")} if web else set())
        check(SILENT <= first.keys() and len(own) == 1, f"the page lists all eight, and the switch's own {first}")
        order = sorted(first, key=first.get)
        one, other = next(x for x in zip(order, order[1:]) if SILENT.issuperset(x))
        press(first[one], {one}, f"{one}'s button: it goes, and all others stay")
        press(first[one], set(), f"once more, from a page that still shows it: {other}, the next in the table, stays too")
        talk({other})
        press(table()[other], {other}, f"{other}'s own button: it goes, and all others stay")
        press(first[min(own)], set(), "the switch's own address stays, whoever asks")
        talk(SILENT)
        check(table().keys() == first.keys(), "they talk again: the switch knows all eight")
    finally:
        b.close()
    print("test_l2_delete: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

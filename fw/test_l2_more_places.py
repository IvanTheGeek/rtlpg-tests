#!/usr/bin/env python3
"""test_l2_more_places.py - an address in one of the chip's 64 extra places is listed and deleted like any other, in rtlsim --control.

    fw/test_l2_more_places.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The chip's table of addresses has rows of four places, and each address belongs
to one row. If that is full, an RTL8372 puts the address into one of 64 places
more, behind the 4096 of the rows. A place's number then has 13 bits. A firmware
that reads 12 of them takes the first of the 64 for place 0.

Nine computers talk whose addresses belong to one row, and then no more:
- the command l2 lists all nine;
- so does the page, each with a place of its own;
- the button beside each of the nine deletes that address and no other.
Multicast groups are in the same table. Once its last member has left, one has
to be gone from there, or the switch still sends it to that port:
- a group of the same row, which is full when somebody joins;
- one that is at place 0, the first of the table.
An object-model image has the list as state.l2, and the button as do l2.delete.
"""
import argparse, json, os, re, sys
from test_port_status import Bench, PROMPT, fwcli, paths
from test_page import Web
from test_l2_after_group import JOIN, LEAVE, igmp

# A row is the XOR of an address's groups of ten bits, so it stays when a bit and the one ten places up change. On an RTL8372
# nine such addresses were at 26c to 26f and at 1000 to 1004, and the group of that row at 1005 (the VLAN is 1)
NINE = {(0x02534b3c9343 ^ i ^ i << 10).to_bytes(6, "big").hex(":") for i in (0, 1, 2, 4, 8, 16, 32, 64, 128)}
SAME_ROW, FIRST_ROW = "239.83.75.1", "239.0.0.240"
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
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 20_000_000)[1], a.board)
        for p in (at, theirs):
            b.link(p, True)
        b.advance(b.now + 1_500_000)
        web = None if fw.om else Web(b, at, re.search(r"Current IP: ([\d.]+)", fw.send("ip"))[1])

        def chip():
            """What is in the chip's table: {address: place}, and the places of the groups"""
            there, groups = {}, []
            for place, x, y, _ in (l.split() for l in b.table("l2")):
                if int(y, 16) >> 28 & 3 == 1:
                    groups.append(int(place, 16))
                else:
                    there[bytes.fromhex(y[4:] + x).hex(":")] = int(place, 16)
            return there, groups

        def hears(*frames):
            for f in frames:
                b.sim.nic_inject(theirs, f)
            b.advance(b.now + 50_000)

        def talk():
            """The nine, and where the chip has them then"""
            hears(*(b"\xff" * 6 + bytes.fromhex(m.replace(":", "")) + b"\x88\xb5" + bytes(46) for m in sorted(NINE)))
            return sorted(p for m, p in chip()[0].items() if m in NINE)

        def page():
            """{address: its place}, as the page lists them"""
            if fw.om:
                return {v.lower(): int(k.split(".")[2]) for k, v in fw.get("state.l2").items() if k.endswith(".mac")}
            return {e["mac"].lower(): int(e["idx"], 16) for e in json.loads(web.ask("GET", "/l2.json?idx=0")[2])}

        places = talk()
        if places != [*range(0x26c, 0x270), *range(0x1000, 0x1005)]:
            print(f"note: this rtlsim has places of its own, and not the chip's: the nine are at {' '.join(f'{p:x}' for p in places)}")
        check(len(places) == 9, "nine computers talk: the chip knows all nine")
        said = (str(fw.get("state.l2")) if fw.om else fw.send("l2")).lower()
        n = sum(m in said for m in NINE)
        check(n == 9, f"the command l2 lists {n} of the nine")
        listed = {m: p for m, p in page().items() if m in NINE}
        check(len(listed) == len(set(listed.values())) == 9, f"the page lists {len(listed)} of them, at {len(set(listed.values()))} places")
        wrong = []
        for m, place in sorted(listed.items(), key=lambda x: x[1]):
            before = chip()[0]
            if m not in before:
                continue		# another one's button has done it
            if fw.om:
                fw.send(f"do l2.delete {place}")
            else:
                web.ask("GET", f"/l2_del.json?idx={place}")
            gone = before.keys() - chip()[0].keys()
            if gone != {m}:
                wrong.append(f"{m}'s deletes {' '.join(sorted(gone)) or 'none'}")
        check(listed and not wrong, "each button beside them deletes its own address and no other" if not wrong else f"a button doesn't delete the address beside it: {', '.join(wrong)}")

        talk()
        fw.config("igmp on")
        hears(igmp(LEAVE, SAME_ROW))		# who joins and leaves has an address, too
        for name, group in (("a group whose row is full", SAME_ROW), ("a group at the table's first place", FIRST_ROW)):
            addresses, others = chip()
            hears(igmp(JOIN, group))
            joined = [p for p in chip()[1] if p not in others]
            hears(igmp(LEAVE, group))
            now = chip()
            check(len(joined) == 1 and now == (addresses, others),
                  f"{name}, at {' '.join(f'{p:x}' for p in joined) or 'no place'}: after the last one has left it is {'gone' if now[1] == others else 'STILL THERE'}"
                  f"{'' if now[0] == addresses else ', and of the addresses ' + ' '.join(sorted(now[0].keys() ^ addresses.keys()))}")
    finally:
        b.close()
    print("test_l2_more_places: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

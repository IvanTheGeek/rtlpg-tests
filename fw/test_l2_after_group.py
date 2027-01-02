#!/usr/bin/env python3
"""test_l2_after_group.py - after a multicast group has gone, a look at the learned addresses deletes none of them, in rtlsim --control.

    fw/test_l2_after_group.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The groups are in the chip's table of addresses, too. The firmware deletes one
by setting a bit, "clear", beside the command. With the bit still set, an
RTL8372 deletes what the firmware only reads next. So a firmware that lists the
addresses then has the switch forget all those computers, and what is for one
of them goes to every port. It forgets the other groups, too, which somebody is
still in, and then what is for these reaches nobody.

Eight computers talk, and then no more. Somebody joins two groups and leaves one
of them again, which takes it out of the table. And then, each time on a switch
that has just started, the table has all of them as before, the switch's own
address too, and the other group, after
- the command l2, which has to list them;
- the page's list, which has to do so, too;
- a request to delete the switch's own address, which the switch refuses.
An object-model image has the same list as state.l2, and do l2.delete.
"""
import argparse, json, os, re, struct, sys
from test_port_status import Bench, PROMPT, fwcli, paths
from test_page import Web
from bench import csum, ip_bytes

SILENT = {f"02:00:00:00:00:{h:02x}" for h in range(0x11, 0x19)}
JOIN, LEAVE, GROUP, OTHER = 0x16, 0x17, "239.1.2.3", "239.1.2.4"
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def igmp(kind, group=GROUP):
    """What a computer says to join the group or to leave it, by IGMPv2"""
    to = ip_bytes(group if kind == JOIN else "224.0.0.2")
    m = struct.pack("!BBH4s", kind, 0, 0, ip_bytes(group))
    m = m[:2] + struct.pack("!H", 0xffff ^ csum(m)) + m[4:]
    h = struct.pack("!BBHHHBBH4s4s", 0x46, 0xc0, 24 + len(m), 0, 0, 1, 2, 0, ip_bytes("192.168.77.9"), to) + b"\x94\x04\0\0"
    h = h[:10] + struct.pack("!H", 0xffff ^ csum(h)) + h[12:]
    return (bytes((1, 0, 0x5e, to[1] & 0x7f, to[2], to[3], 2, 0, 0, 0, 0, 0x11, 8, 0)) + h + m).ljust(60, b"\0")


def table(b):
    """The chip's: {address: (its place, whether it is a fixed one)}, and how many groups"""
    there, groups = {}, 0
    for place, x, y, z in (l.split() for l in b.table("l2")):
        if int(y, 16) >> 28 & 3 == 1:
            groups += 1
        else:
            there[bytes.fromhex(y[4:] + x).hex(":")] = int(place, 16), bool(int(z, 16) >> 16 & 1)
    return there, groups


def after(a, what, lists, look):
    """Of two groups one goes, and then this look at the table: look(fw, web, the place of the switch's own address)"""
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
        if fw.om and "page" in what:
            return
        fw.config("igmp on")

        def hears(*frames):
            for f in frames:
                b.sim.nic_inject(theirs, f)
            b.advance(b.now + 50_000)
            return table(b)
        before, _ = hears(*(b"\xff" * 6 + bytes.fromhex(m.replace(":", "")) + b"\x88\xb5" + bytes(46) for m in sorted(SILENT)))
        own = [m for m, (_, fixed) in before.items() if fixed]
        stay = {m: before.get(m) for m in SILENT | set(own)}
        groups = [hears(igmp(*says))[1] for says in ((JOIN, OTHER), (JOIN,), (LEAVE,))]
        if None in stay.values() or len(own) != 1 or groups != [1, 2, 1]:
            check(False, f"{what}: before it, the table has the eight computers, the switch itself, a group, and for a while another one {before, groups}")
            return
        said = (look(fw, web, before[own[0]][0]) or "").lower()
        now, groups = table(b)
        lost = sum(now.get(m) != e for m, e in stay.items())
        listed = sum(m in said for m in stay)
        check(not lost and (listed == len(stay) or not lists) and groups == 1,
              f"{what}: " + (f"{listed} of {len(stay)} addresses listed, " if lists else "") + f"{len(stay) - lost} of {len(stay)} still in the table, "
              + ("and the other group" if groups else "and not the other group"))
    finally:
        b.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    after(a, "the command l2", True, lambda fw, web, own: str(fw.get("state.l2")) if fw.om else fw.send("l2"))
    after(a, "the page's list", True, lambda fw, web, own: web.ask("GET", "/l2.json?idx=0")[2].decode())
    after(a, "a request to delete the switch's own address", False,
          lambda fw, web, own: fw.send(f"do l2.delete {own}") if fw.om else web.ask("GET", f"/l2_del.json?idx={own}")[2].decode())
    print("test_l2_after_group: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

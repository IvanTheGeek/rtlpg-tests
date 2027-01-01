#!/usr/bin/env python3
"""test_update_keeps.py - an update keeps the saved settings, also one from another version, in rtlsim --control.

    fw/test_update_keeps.py NEW [--old OLD] [--board FILE] [--rtlsim build/rtlsim]

The switch runs OLD, say the version that a real one has; without one, NEW
itself. It gets a setting of every kind at its CLI (SETTINGS), they are saved,
and a power cut restarts it. Each has to show then: in the chip's registers
and VLANs, or where SETTINGS says. Now the switch's web page installs NEW:
- NEW starts, and its page opens with the saved password, not the built-in one;
- all that the settings changed with OLD is the same with NEW.
With another OLD, NEW's page then installs that one again, the way back, and
the same has to hold once more.

Two versions can also say one setting in two ways, so look at what isn't the
same: it need not be lost. An image with the object model doesn't read what
one from before it has saved (RTLPlayground's om/DESIGN.md, 15.2).
"""
import argparse, json, os, re, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../oldnew"))
from bench import Bench, Host, PROMPT, ip_bytes
import fwcli
import layout

# A setting of every kind, in the CLI of before the object model, and where it shows if that isn't the chip: a file of the web
# page or a command that says it. {a}, {b}, {c} and {h} are copper ports, the computer's is {h}; {s} is an SFP cage's port and
# {slot} its slot, since firmwares differ in which of the two `sfp` means. {b} and {c} have nothing of their own, being a LAG.
SETTINGS = (
    ("ip 192.168.10.20", "information.json"), ("gw 192.168.10.9", "information.json"), ("netmask 255.255.254.0", "information.json"),
    ("hostname kept", "information.json"), ("mac 02:11:22:33:44:55", "information.json"), ("session 900", "information.json"),
    ("vlan 10 office {a}", ""), ("vlan 30 {a}t {h}t", ""), ("vlan 20 {h}", "vlanlist.json"), ("pvid {a} 10", ""),
    ("pvid {h} 20", ""), ("vlan 20 mgmt", "vlanlist.json"), ("ingress {a}t", ""), ("isolate {a} {b} {c}", ""), ("mirror {a} {b}r {c}t", ""),
    ("lag 1 {b} {c}", ""), ("laghash 1 smac dmac", ""), ("lag 2 lacp {s}", "lag.json"),
    ("port {a} name uplink", "ports.json"), ("port {a} lldp block", "lldp.json"), ("port {a} 100m", ""), ("port {a} duplex half", ""),
    ("port {a} off", ""), ("sfp {s} 1g", ""), ("sfp {slot} 1g", ""), ("mtu {a} 5000", ""), ("eee off {a}", ""),
    ("storm {a} bcast 100 pps", ""), ("bw in {a} 0100; bw in {a} drop", ""), ("bw in {h} fc; bw in {h} 20000", ""), ("bw out {a} 0200", ""),
    ("igmp on", ""), ("lldp on", "lldp.json"), ("loop on", "loop.json"), ("led off", "information.json"),
    ("stp prio 4", "stp.json"), ("stp hello 3", "stp.json"), ("stp fwd 20", "stp.json"), ("stp maxage 30", "stp.json"),
    ("stp txhold 5", "stp.json"), ("stp version stp", "stp.json"), ("stp pathcost short", "stp.json"), ("stp bpdu filter", "stp.json"),
    ("stp port {a} cost 50", "stp.json"), ("stp port {a} prio 32", "stp.json"), ("stp port {a} p2p on", "stp.json"),
    ("stp port {a} guard root", "stp.json"), ("stp port {a} filter on", "stp.json"), ("stp port {h} edge on", "stp.json"),
    ("stp lag 1 cost 99", "stp.json"), ("stp on", "stp.json"),
    ("syslog ip 192.168.10.8", "information.json"), ("syslog port 5514", "information.json"), ("syslog on", "syslog"),
    ("dns server 192.168.10.7 192.168.10.6", "dns"), ("ntp server 192.168.10.5", "ntp"), ("ntp interval 30", "ntp"),
    ("ntp timezone +05:30", "ntp"), ("ntp dst eu", "ntp"), ("ntp on", "ntp"))
PASSWORD, BUILT_IN = "kept-too", "1234"
# Registers that hold no setting: what SFP modules and the chip's tables are read by, the last L2 flush, spanning tree's port states
WORK = {*range(0x418, 0x434), *range(0x5cac, 0x5cd8), 0x53d4, 0x5310}
failures = 0


def check(cond, msg, *which):
    """PASS or FAIL, and for a FAIL which ones"""
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg, *(() if cond else which), sep="\n      ", flush=True)
    failures += not cond


def module():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "sfp.bin")
        subprocess.run([sys.executable, os.path.join(paths.OVS, "tools/mksfp.py"), path], check=True)
        with open(path, "rb") as f:
            return f.read()


def flat(v, at=""):
    """A page's JSON as {path: value}; an object in a list goes by its first member, such as its port's number"""
    if isinstance(v, dict):
        return {k: x for n, y in v.items() for k, x in flat(y, f"{at}.{n}").items()}
    if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
        return {k: x for y in v for k, x in flat(y, f"{at}[{' '.join(map(str, [*y.items()][0]))}]").items()}
    return {at: str(v)}


class Switch:
    """The simulated switch, and a computer with a browser at its last copper port"""

    def __init__(self, a, old):
        board = json.load(open(a.board or os.path.join(paths.OVS, "boards/swgt024_v2_0_unmanaged.json")))	# rtlsim's default
        small = layout.standard(old) and board.get("flash", {}).get("size", "512K") == "512K"	# no room for an update
        copper, cages = ([p for p in board["ports"] if ("sfp" in p) == sfp] for sfp in (False, True))
        if len(copper) < 4 or not cages:
            sys.exit("test_update_keeps: it takes a board with four copper ports and an SFP cage")
        names = dict(zip("abc", (p["front"] for p in copper)), h=copper[-1]["front"], s=cages[-1]["front"], slot=cages[-1]["sfp"]["slot"])
        self.settings = [(line.format(**names), where) for line, where in SETTINGS]
        self.b, self.board = Bench(a.old, board=a.board, rtlsim=a.rtlsim, args=["--flash-size", "1M"] if small else []), a.board
        self.b.link(copper[-1]["phys"], True, "1g")
        self.b.sfp(cages[-1]["sfp"]["slot"], module())
        self.host = Host(self.b, copper[-1]["phys"])

    def boot(self):
        """The versions that start until the prompt comes, and 20 s more: a loader keeps a new image only after a while"""
        end = self.b.now + 180_000_000
        while not re.search(PROMPT, self.b.take_uart()):
            if self.b.now > end:
                sys.exit(f"test_update_keeps: no prompt: {self.b.pending()[-300:]!r}")
            self.b.advance(self.b.now + 1_000_000)
        self.b.advance(self.b.now + 20_000_000)
        said = self.b.pending()
        self.fw = fwcli.FwCli(lambda line: self.b.console(line, self.b.now + 10_000_000)[1], self.board)
        self.host.sw_mac = None
        return re.findall(r"Software version: (\S+)", said)

    def web(self, method, path, body=b"", kind="text/plain;charset=UTF-8"):
        """(status, body) of the switch's answer, or (None, b"")"""
        head = f"{method} {path} HTTP/1.1\r\nCookie: {self.cookie}\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n\r\n"
        r = self.host.http(head.encode() + body, self.b.now + (120_000_000 if body else 10_000_000))
        if not isinstance(r, bytes) or not r.startswith(b"HTTP/1."):
            return None, b""
        self.cookie = (re.findall(r"(?i)set-cookie: *(session=\w+)", r.decode("latin-1")) or [self.cookie])[0]
        return int(r.split()[1]), r.partition(b"\r\n\r\n")[2]

    def login(self, password):
        """Whether the page opens with it"""
        self.cookie = ""
        self.web("POST", "/login", f"pwd={password}".encode(), "application/x-www-form-urlencoded")
        return self.cookie != ""

    def post_file(self, path, field, data):
        bnd = "----kept0123456789"
        head = f'--{bnd}\r\nContent-Disposition: form-data; name="{field}"; filename="f"\r\nContent-Type: application/octet-stream\r\n\r\n'
        return self.web("POST", path, head.encode() + data + f"\r\n--{bnd}--\r\n".encode(), f"multipart/form-data; boundary={bnd}")

    def chip(self):
        """{register or VLAN: value}"""
        regs = (l.split() for l in self.b.reg_dump())
        return {**{f"{r[0]} {r[1]}": r[2] for r in regs if r[0] != "r" or int(r[1], 16) not in WORK},
                **{f"VLAN {int(v, 16)}": entry for v, entry in map(str.split, self.b.table("vlan"))}}

    def says(self, where):
        """{what: value} of a place where settings show; with the object model that is one list of them all"""
        if self.fw.om:
            return self.fw.get("-d")
        if not where.endswith(".json"):
            said = self.fw.send(where).partition("\n")[2].strip("> \r\n") if where else ""
            return {f"{where}: {x.split()[0]}": x for x in re.split(r", |\n", said) if x.strip()}	# "interval 30 min" is ntp's interval
        status, body = self.web("GET", "/" + where)
        page = json.loads(body) if status == 200 else {}
        for p in page.get("ports", []) if where == "stp.json" else []:
            p.update(st=None, role=None, f=p["f"] & 0x3f)	# what the port does now is no setting: state, role, two flags
        return {where + k: v for k, v in flat(page).items()} if page else {}

    def all(self):
        places = [""] if self.fw.om else dict.fromkeys(where for _, where in self.settings)
        return {**self.chip(), **{k: v for where in places for k, v in self.says(where).items()}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("new")
    ap.add_argument("--old")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    a.old = a.old or a.new
    old, new = (open(f, "rb").read() for f in (a.old, a.new))
    sw = Switch(a, old)
    try:
        sw.boot()
        sw.login(BUILT_IN)
        plain, touched = sw.all(), {}
        last = dict(plain)
        for line, where in sw.settings:
            last.update(sw.chip())
            try:
                sw.fw.config(*line.split("; "))
            except fwcli.Refused as e:
                print("      not a setting of this firmware:", " ".join(str(e).split()), flush=True)
                if sw.fw.om:
                    sw.fw.send("discard")
                continue
            if line.startswith("ip "):
                sw.host.sw_ip = ip_bytes(line[3:])
            sw.host.sw_mac = None
            sw.b.advance(sw.b.now + 1_000_000)
            now = {**sw.chip(), **sw.says(where)}
            touched[line] = {k for k, v in now.items() if v != last.get(k)}
            last.update(now)
        sw.fw.config(f"passwd {PASSWORD}")
        sw.login(PASSWORD)
        if sw.fw.om:
            sw.fw.send("save")
        else:
            sw.post_file("/config", "configuration", "\n".join(["; ".join(touched).replace("; ", "\n"), f"passwd {PASSWORD}", ""]).encode())
        sw.b.pending()
        sw.b.sim.powercut()
        sw.boot()
        sw.login(PASSWORD)
        kept = sw.all()
        sw.b.advance(sw.b.now + 7_000_000)
        again = sw.all()
        made = {k for k, v in kept.items() if v != plain.get(k) and v == again.get(k)}	# and doesn't change by itself
        mute = [line for line, where in sw.settings if line in touched and not
                any(k in made for k in touched[line] if sw.fw.om or k.startswith(where))]
        check(len(touched) >= 50 and not mute, f"{len(touched)} settings show after a restart, in {len(made)} places", *mute)

        for what, image in (("the update", new), ("the way back", old))[:1 + (new != old)]:
            sw.login(PASSWORD)
            sw.b.pending()
            sw.post_file("/upload", "uploadedfile", image)
            starts = sw.boot()
            check(len(starts) == 2 and starts[1].encode() in image, f"{what}: {' installs '.join(starts)}")
            check(not sw.login(BUILT_IN) and sw.login(PASSWORD), f"{what}: the page opens with the saved password alone")
            now = sw.all()
            lost = {k for k in made if now.get(k) != kept[k]}
            by = {line: lost & places for line, places in touched.items()}
            by["what they led to later"] = lost.difference(*touched.values())
            check(not lost, f"{what}: {len(made) - len(lost)} of the {len(made)} places are as they were", *(
                f"{line}: " + ", ".join(f"{k} was {kept[k]}, is {now.get(k)}" for k in sorted(places)) for line, places in by.items() if places))
    finally:
        sw.b.close()
    print("test_update_keeps: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

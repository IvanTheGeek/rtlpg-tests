#!/usr/bin/env python3
"""test_page.py - the web page's Ports tab sets an SFP cage's speed, and says what comes of it, in rtlsim --control.

    fw/test_page.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

There is a 10G module in every cage. For each in turn, somebody opens the
Ports tab, chooses a speed in the row of the cage's port and presses Apply:
that is the page's own script, out of the image and run by node, which has
enough of a browser here (PAGE), and everything it asks goes to the switch.
- The switch takes what the page sends, and the page says so;
- the port has a link at that speed, with a cable whose other end has it too,
  the other cage's port keeps its own, and "auto" has the first at 10G again;
- where the switch refuses a command, the page shows why. The test answers
  there in the switch's place. A board without a cage has that only, in the row
  of its first port.

Skipped without node, and on an object-model image, whose page is another one.
"""
import argparse, gzip, json, os, re, shutil, subprocess, sys, tempfile
from test_port_status import Bench, PROMPT, fwcli, paths
from bench import Host

# What it reads is a line of JSON with the script, the IDs in the page's HTML, the port and the speed, and then a line for
# each answer: [status, body]. It writes a line for each request, and then what the page says after Apply: null if it has
# said nothing half a second after its last command was answered
PAGE = r"""
"use strict";
const vm = require("vm"), ids = {}, asked = [], say = o => process.stdout.write(JSON.stringify(o) + "\n");
let pressed = false, quiet;
class El {
  constructor(tag) {
    Object.assign(this, { tag, kids: [], on: {}, id: "", className: "", text: "", style: { setProperty() {} }, dataset: {} });
    this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
  }
  setAttribute(k, v) { if (k === "class") this.className = v; else this[k] = String(v); }
  getAttribute(k) { return k in this ? this[k] : null; }
  appendChild(c) { this.kids.push(c); if (pressed && /^toast/.test(c.className)) say({ said: c.textContent }); return c; }
  addEventListener(type, f) { (this.on[type] = this.on[type] || []).push(f); }
  insertRow() { return this.appendChild(new El("tr")); }
  insertCell() { return this.appendChild(new El("td")); }
  get tBodies() { this.body = this.body || this.appendChild(new El("tbody")); return [this.body]; }
  get rows() { return this.kids.filter(k => k.tag === "tr"); }
  get firstChild() { return this.kids[0]; }
  get textContent() { return this.text + this.kids.map(k => k.textContent).join(""); }
  set textContent(s) { this.text = String(s); this.kids = []; }
  get innerHTML() { return this.textContent; }
  set innerHTML(s) { this.textContent = s; }
  get value() { return this.chosen !== undefined ? this.chosen : this.tag === "select" && this.kids.length ? this.kids[0].value : ""; }
  set value(v) { this.chosen = String(v); }
  getBoundingClientRect() { return { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  removeAttribute(k) { delete this[k]; }
  remove() {}
  focus() {}
  all(tag) { return this.kids.flatMap(k => [...(k.tag === tag ? [k] : []), ...k.all(tag)]); }
  get byId() { return this.kids.reduce((o, k) => Object.assign(o, k.id && { [k.id]: k }, k.byId), {}); }
}
require("readline").createInterface({ input: process.stdin }).on("line", l => {
  if (!asked.start) return start(JSON.parse(l));
  asked.shift()(JSON.parse(l));
});
function start({ script, html, port, speed }) {
  asked.start = true;
  html.forEach(id => { ids[id] = new El(""); ids[id].id = id; });
  const made = id => Object.values(ids).reduce((e, x) => e || x.byId[id], null);
  const document = Object.assign(new El("document"), { documentElement: new El("html"), body: new El("body"), activeElement: null, hidden: false,
    createElement: tag => new El(tag), createTextNode: s => Object.assign(new El(""), { text: s }), getElementById: id => ids[id] || made(id) || null });
  const page = { document, setTimeout, clearTimeout, setInterval, clearInterval, AbortController, console, navigator: { language: "en" }, addEventListener() {},
    location: { hash: "#ports", href: "", reload() {} }, history: { replaceState() {} }, localStorage: { getItem: () => null, setItem() {} },
    matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1000, innerHeight: 1000,
    fetch: (path, o = {}) => new Promise(done => { clearTimeout(quiet); asked.push(done); say({ method: o.method || "GET", path, body: o.body || "" }); })
      .then(([status, body]) => {
        if (pressed === "sent" || pressed && o.method === "POST") { pressed = "sent"; quiet = setTimeout(() => say({ said: null }), 500); }
        return { ok: status === 200, status, text: async () => body, json: async () => JSON.parse(body) };
      }) };
  page.window = page;
  vm.runInNewContext(script, page);
  const since = Date.now(), wait = setInterval(() => {
    const row = ids.ptable.tBodies[0].rows.find(r => r.kids[0].textContent.split(" ")[0] === port);		// "9 (SFP)", "1"
    if (!row) return Date.now() - since > 30000 && say({ said: "(the tab has no row for port " + port + ")" });
    clearInterval(wait);
    const choice = row.all("select")[0];
    if (!choice.kids.some(o => o.value === speed)) return say({ said: "(the row has only " + choice.kids.map(o => o.value) + ")" });
    choice.value = speed;
    pressed = true;
    row.all("button")[0].on.click.forEach(f => f.call(row, {}));
  }, 20);
}
"""
failures = 0


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


class Web:
    """Somebody who is logged in, at a computer on a port"""

    def __init__(self, b, port, ip):
        self.b, self.cookie = b, b""
        self.host = Host(b, port, ip=ip.rsplit(".", 1)[0] + ".1", switch_ip=ip)
        m = re.search(rb"(?i)set-cookie: *(session=\w+)", self.ask("POST", "/login", "pwd=1234", "application/x-www-form-urlencoded")[1])
        self.cookie = m[1]
        self.script, html = (self.ask("GET", p)[2].decode() for p in ("/app.js", "/index.html"))
        self.ids = re.findall(r'\bid="?([\w-]+)', html)

    def ask(self, method, path, body="", kind="text/plain;charset=UTF-8"):
        """(status, headers, body)"""
        head = f"{method} {path} HTTP/1.1\r\n".encode() + (b"Cookie: " + self.cookie + b"\r\n" if self.cookie else b"")
        if method == "POST":
            head += f"Content-Type: {kind}\r\nContent-Length: {len(body)}\r\n".encode()
        r = self.host.http(head + b"\r\n" + body.encode(), self.b.now + 20_000_000)
        head, _, text = r.partition(b"\r\n\r\n")
        if b"gzip" in head:
            text = gzip.decompress(text)
        return int(head.split()[1]), head, text

    def choose(self, port, speed, refused=None):
        """Load the page, choose that speed in the port's row, press Apply: what it sent, [(command, status)], and said.
        With `refused`, its command doesn't get to the switch: that is the answer"""
        sent = []
        with subprocess.Popen(["node", "-e", PAGE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as node:
            def tell(x):
                node.stdin.write(json.dumps(x) + "\n")
                node.stdin.flush()
            tell({"script": self.script, "html": self.ids, "port": port, "speed": speed})
            for line in node.stdout:
                x = json.loads(line)
                if "said" in x:
                    node.kill()
                    return sent, x["said"]
                post = x["method"] == "POST"
                status, _, body = (400, b"", refused.encode()) if post and refused else self.ask(x["method"], x["path"], x["body"])
                if post:
                    sent.append((x["body"], status))
                tell([status, body.decode("utf-8", "replace")])
        return sent, "(its script has ended)"


def module(speed):
    """The EEPROM of a module. By the tool's command line, which every rtlsim has"""
    with tempfile.TemporaryDirectory() as d:
        subprocess.run([sys.executable, os.path.join(paths.OVS, "tools/mksfp.py"), f"{d}/m", "--speed", speed], check=True, stdout=subprocess.DEVNULL)
        with open(f"{d}/m", "rb") as f:
            return f.read()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if not shutil.which("node"):
        print("test_page: SKIPPED (no node)")
        return 0
    ports = json.load(open(a.board or os.path.join(paths.OVS, "boards/swgt024_v2_0_unmanaged.json")))["ports"]	# rtlsim's default
    cages = {p["front"]: (p["sfp"]["slot"], p["phys"]) for p in ports if "sfp" in p}
    b = Bench(a.image, board=a.board, rtlsim=a.rtlsim)
    try:
        b.wait_uart(PROMPT, 30_000_000)
        b.advance(b.now + 10_000)
        fw = fwcli.FwCli(lambda line: b.console(line, b.now + 3_000_000)[1], a.board)
        if fw.om:
            print("test_page: SKIPPED (an object-model image)")
            return 0
        at = next(p["phys"] for p in ports if "sfp" not in p)
        b.link(at, True)
        for slot, phys in cages.values():
            b.link(phys, True, "10g")
            b.sfp(slot, module("10g"))
        b.advance(b.now + 4_000_000)
        web = Web(b, at, re.search(r"Current IP: ([\d.]+)", fw.send("ip"))[1])

        def links():
            b.advance(b.now + 3_000_000)
            v = fw.read("stat")
            return {f: v.get(f"state.port.{f}.speed") if v.get(f"state.port.{f}.link") == "up" else "down" for f in cages}
        all_up = dict.fromkeys(cages, "10g")
        got = links()
        if cages:
            check(got == all_up, f"a 10G module in every cage, and a cable with 10G: links {got}")
        front = ports[0]["front"]		# without a cage
        for front, (_, phys) in sorted(cages.items()):
            b.link(phys, True, "1g")
            sent, said = web.choose(front, "1g")
            got = links()
            check(sent and all(s == 200 for _, s in sent) and said, f"port {front}'s row, 1G, Apply: the switch takes what the page sends {sent}, and it says {said!r}")
            check(got == {**all_up, front: "1g"}, f"port {front} has a link at that speed, its cable's other end too, and nothing else changes {got}")
            b.link(phys, True, "10g")
            sent, said = web.choose(front, "auto")
            got = links()
            check(got == all_up, f"its row, Auto, Apply: 10G again, as the module {got} {sent}")
        why = "Error: that is the test's answer"
        sent, said = web.choose(front, "1g", why + "\nand more")
        check(sent and said == why, f"a command that the switch refuses: the page shows why {sent, said}")
    finally:
        b.close()
    print("test_page: " + ("ALL PASS" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

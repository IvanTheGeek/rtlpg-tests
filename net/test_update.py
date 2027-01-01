#!/usr/bin/env python3
"""test_update.py - a firmware update through the web UI, on a persistent flash.

    net/test_update.py IMAGE [--board FILE] [--rtlsim build/rtlsim]

The switch boots IMAGE on a --flash file; Linux in a private network
namespace (a tap on the --nic socket, as test_net.py) logs in and uploads
images as RTLPlayground's tools/fwupdate.py does (a multipart POST to
/upload). Checks:
- a good image is staged, verified at the next boot, copied into place, and
  the switch comes back with its saved config (a hostname, saved from the web
  as the UI saves: the config file by POST /config on compact-layout and
  feat/sched, set/apply/save by POST /cli on main). Its upload runs across
  loader_confirm(), 15 s (LDR_CONFIRM_S) after the boot, which reads the
  loader's boot counter: before RTLPlayground 56db072 it read it into
  flash_buf, where the upload keeps its next page between packets, and the
  read-back refused the image ("checksum failed"). So the upload stops in the
  middle of a page until rtlsim's flash trace has that read;
- a corrupted image is refused, and the switch carries on;
- if IMAGE can resume an install a reset broke off ("Resuming the update"),
  a power cut in the middle of the copy (rtlsim killed: the flash file is
  written through, so it keeps what was programmed) and a power-on finish
  the install.
An image for the standard flash layout (lib/layout.py) gets a chip of 1 MB, if
the board's is smaller: with less, the firmware refuses an update, which is
checked first. It has no loader, so there is no counter to wait for.
The peer is there before the switch, so the firmware's clock runs with the wall
clock from its boot on (rtlsim --realtime). Needs sudo; skipped without it.
Real time: ~1.5 min.
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths
import layout
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "../fw"))
from console import Console, PROMPT
import fwcli

failures = 0
IP = "192.168.10.247"	# config.txt's, on every branch
HOSTNAME = "update-test"
CONFIRM, PROGRAM = b"addr=03a000", b"cmd=02"	# in --trace-flash's words: a read of LDR_BOOTCNT, a page written
# In the switch's network: a request from stdin to its web server, as it comes, and the answer's body to stdout. The switch may refuse
# it before it has all come
RELAY = """
import http.client, socket, sys
with socket.create_connection((sys.argv[1], 80), 120) as s:
    try:
        while d := sys.stdin.buffer.read1():
            s.sendall(d)
    except (BrokenPipeError, ConnectionResetError):
        pass
    r = http.client.HTTPResponse(s)
    r.begin()
    sys.stdout.buffer.write(r.read())
"""


def check(cond, msg):
    global failures
    print(("PASS  " if cond else "FAIL  ") + msg)
    failures += not cond


def sudo(*cmd, **kw):
    return subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True, **kw)


class Switch:
    """rtlsim on the flash file, with Linux on port 4 through a tap. The image
    only fills a new flash file; an existing one is powered on as it is."""

    def __init__(self, a, d, ns, *options):
        self.d, self.ns = d, ns
        sock, self.trace = os.path.join(d, "nic.sock"), os.path.join(d, "flash.log")
        self.bridge = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", ns, sys.executable,
                                        os.path.join(HERE, "tapbridge.py"), sock, "rtap0"], stdout=subprocess.PIPE)
        self.bridge.stdout.readline()		# it waits for rtlsim now
        with open(self.trace, "wb") as f:
            self.c = Console(a.rtlsim, a.image, ["--flash", os.path.join(d, "flash.bin"), "--trace-flash", "--nic", sock,
                                                 "--nic-port", "4", *(["--board", a.board] if a.board else []), *options], stderr=f)
        self.booted = 0

    def boot(self, timeout=60):
        """Waits for the prompt. The boot has read the counter once by then; the next time is loader_confirm()'s."""
        up = self.c.expect(PROMPT, timeout)
        self.booted = os.path.getsize(self.trace)
        return up

    def since_boot(self):
        """The flash trace from the prompt on."""
        with open(self.trace, "rb") as f:
            f.seek(self.booted)
            return f.read()

    def past_confirm(self):
        end = time.time() + 60
        while CONFIRM not in self.since_boot() and time.time() < end:
            time.sleep(0.2)

    def curl(self, *args, timeout=120):
        jar = os.path.join(self.d, "cookies")
        return sudo("ip", "netns", "exec", self.ns, "curl", "-s", "--max-time", str(timeout), "-b", jar, "-c", jar,
                    *args, timeout=timeout + 30)

    def login(self):
        self.curl("-o", "/dev/null", "-d", "pwd=1234", f"http://{IP}/login")

    def upload(self, path, pause=lambda: None):
        """Posts the image, with a pause after 10000 bytes of it: 39 pages, and 16 bytes that wait for the rest of theirs."""
        with open(path, "rb") as f, open(os.path.join(self.d, "cookies")) as jar:
            img, session = f.read(), re.search(r"\tsession\t(\S+)", jar.read())
        head = (b'--image\r\nContent-Disposition: form-data; name="uploadedfile"; filename="image.bin"\r\n'
                b"Content-Type: application/octet-stream\r\n\r\n")
        tail = b"\r\n--image--\r\n"
        post = (f"POST /upload HTTP/1.1\r\nHost: {IP}\r\nCookie: session={session and session[1]}\r\n"
                f"Content-Type: multipart/form-data; boundary=image\r\nContent-Length: {len(head + img + tail)}\r\n"
                "Connection: close\r\n\r\n").encode()
        with subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", self.ns, sys.executable, "-c", RELAY, IP],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as p:
            p.stdin.write(post + head + img[:10000])
            pause()
            try:
                p.stdin.write(img[10000:] + tail)
            except BrokenPipeError:
                pass
            answer = p.communicate()[0]
        return answer.decode(errors="replace").strip()

    def save(self, om):
        """A hostname saved as the UI saves the config."""
        if om:
            r = self.curl("--data-binary", f"set sys.hostname {HOSTNAME}\napply\nsave\n", f"http://{IP}/cli")
            return r.stdout.count("ok") == 3
        cfg = os.path.join(self.d, "config.txt")
        with open(cfg, "w") as f:
            f.write(f"ip {IP}\ngw 192.168.10.1\nnetmask 255.255.255.0\nhostname {HOSTNAME}\n")
        r = self.curl("-F", f"configuration=@{cfg};filename=config.txt", f"http://{IP}/config")
        return r.returncode == 0

    def wait_boots(self, n):
        """Waits for the n-th boot to reach its prompt, for as long as the console says something once a minute."""
        end, said = 0, -1
        while boots(self.c.log.decode(errors="replace")) < n:
            if len(self.c.log) > said:
                end, said = time.time() + 60, len(self.c.log)
            elif time.time() > end:
                break
            self.c.expect(PROMPT, 1)
        return self.boot()

    def close(self):
        self.bridge.terminate()
        self.bridge.wait()
        self.c.close()


def boots(log):
    return log.count("Software version:")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--board")
    ap.add_argument("--rtlsim", default=paths.RTLSIM)
    a = ap.parse_args()
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        print("update: no passwordless sudo, skipped")
        return 0
    img = open(a.image, "rb").read()
    resumes, loader = b"Resuming the update" in img, not layout.standard(img)
    size = json.load(open(a.board))["flash"]["size"] if a.board else "512K"
    small = not loader and size == "512K"
    options = ["--flash-size", "1M"] if small else []

    d = tempfile.mkdtemp(prefix="rtlsim-update-")
    ns = f"rtlsimu{os.getpid()}"
    nsx = ["ip", "netns", "exec", ns]
    for cmd in (["ip", "netns", "add", ns], [*nsx, "ip", "tuntap", "add", "dev", "rtap0", "mode", "tap"],
                [*nsx, "ip", "addr", "add", "192.168.10.1/24", "dev", "rtap0"], [*nsx, "ip", "link", "set", "rtap0", "up"]):
        sudo(*cmd)
    bad = os.path.join(d, "bad.bin")
    open(bad, "wb").write(img[:0x5000] + bytes([img[0x5000] ^ 0xff]) + img[0x5001:])
    sw = None
    try:
        if small:
            sw = Switch(a, d, ns)
            sw.boot()
            sw.login()
            verdict = sw.upload(a.image)
            sw.c.expect(b"nothing", 2)
            log = sw.c.log.decode(errors="replace")
            check("400 Bad Request" in verdict and "Flash too small for firmware upload" in log and boots(log) == 1,
                  "with a chip of 512 KB it refuses an update" + ("" if "400" in verdict else f", not {verdict[:60]!r}") + ", and carries on")
            sw.close()
            os.remove(os.path.join(d, "flash.bin"))
        sw = Switch(a, d, ns, *options)
        up = sw.boot()
        fw = fwcli.FwCli(fwcli.console_sender(sw.c))
        check(up and fw.read("ip").get("state.mgmt.ip") == IP,
              f"first boot on an empty flash comes up on the default config ({IP})")

        sw.login()
        check(sw.save(fw.om), f"a hostname ({HOSTNAME}) saved from the web")
        sw.close()
        sw = Switch(a, d, ns, *options)		# on again: 8 s from the prompt to loader_confirm()
        sw.boot()
        sw.login()
        verdict = sw.upload(a.image, sw.past_confirm if loader else lambda: None)
        before, _, after = sw.since_boot().partition(CONFIRM)
        across = PROGRAM in before and PROGRAM in after
        up = verdict.startswith("OK") and sw.wait_boots(3)
        log = sw.c.log.decode(errors="replace")
        third = log[log.rfind("Software version:"):]
        why = [w for w, bad in (("3 boots", boots(log) != 3),
                                ("loader_confirm() during the upload", loader and not across),
                                ("verified", not re.search(r"found update image!\nChecking integrity\.*Checksum OK", log)),
                                ("staging cleared", "no update image found" not in third)) if bad]
        if up:
            fw = fwcli.FwCli(fwcli.console_sender(sw.c))
            kept = fw.read("hostname").get("sys.hostname")
            if kept != HOSTNAME:
                why.append(f"config kept (hostname {kept!r})")
        check(up and not why, f"a good image{', uploaded across loader_confirm()' if loader else ''} "
              f"({verdict[:30]!r}), is staged, verified, copied, and the switch comes back with its config"
              + (f"; not: {why}" if why else ""))

        if loader:
            sw.past_confirm()
        sw.login()		# the reboots ended the session
        verdict = sw.upload(bad)
        sw.c.expect(b"nothing", 2)
        check("checksum" in verdict.lower() and boots(sw.c.log.decode(errors="replace")) == boots(log),
              f"a corrupted image is refused ({verdict[:60]!r}) and the switch carries on")
        sw.close()
        sw = None

        if not resumes:
            print("power cut: this image can't resume a broken-off install, skipped")
        else:
            os.remove(os.path.join(d, "flash.bin"))
            sw = Switch(a, d, ns)
            sw.boot()
            sw.past_confirm()
            sw.login()
            sw.upload(a.image)
            # cut the power once the copy has started (its first progress dot)
            cut = sw.c.expect(b"Moving firmware to start of flash.", 180)
            sw.c.p.kill()
            sw.c.p.wait()
            done = sw.c.log.decode(errors="replace").split("Moving firmware to start of flash")[-1]
            sw.close()
            sw = Switch(a, d, ns)
            up = sw.boot(180)
            log = sw.c.log.decode(errors="replace")
            check(cut and "Done." not in done and "Resuming the update" in log and up,
                  "a power cut in the middle of the copy: the next power-on resumes it and the switch comes up")
            check(up and fwcli.FwCli(fwcli.console_sender(sw.c)).read("ip").get("state.mgmt.ip") == IP,
                  "and its CLI answers")
    finally:
        if sw:
            sw.close()
        sudo("ip", "netns", "del", ns)
        sudo("rm", "-rf", d)

    print(f"test_update: {'ALL PASS' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

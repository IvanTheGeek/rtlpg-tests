"""handmade.py - one computer at the switch's first copper port, its packets
made by hand: also those that no Linux would send. No privilege, no OVS.

    with plugged_in(a) as (c, p):	the firmware's console, and that computer
        answers(p)			its answer to a ping
        call = Call(p)			a TCP connection to its web server
        call.say(ACK, b"GET ...")	a segment, as odd as you like
        call.hears()			the next one from the switch
        runs_on(c, p)			it answers, and hasn't started again

`a` has a test's arguments: image, board, rtlsim.
"""
import collections, contextlib, itertools, json, os, struct, sys, tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../lib"))
import paths  # noqa: E402,F401  (ovs-rtlpg's libraries on sys.path)
import test_nic  # noqa: E402
from console import Console, PROMPT, boot_mac, peer_ip, switch_ip  # noqa: E402
from test_nic import Peer, csum, eth, ip_bytes, ipv4  # noqa: E402
from waits import until  # noqa: E402

SYN, RST, PSH, ACK, URG = 0x02, 0x04, 0x08, 0x10, 0x20
MSS = bytes.fromhex("020405b4")		# the option in any PC's SYN: segments of 1460 bytes
Segment = collections.namedtuple("Segment", "port seq ack flags data")
numbers = itertools.count(1)


@contextlib.contextmanager
def plugged_in(a):
    """The firmware at its prompt: its console, and the computer, whose frames
    go to the address and the MAC that the firmware says it has."""
    # front port 1 (rtlsim's default board: the SWTG024AS, physical port 4)
    port = next(p["phys"] for p in json.load(open(a.board))["ports"] if "sfp" not in p) if a.board else 4
    with tempfile.TemporaryDirectory() as d:
        sock = os.path.join(d, "nic.sock")
        c = Console(a.rtlsim, a.image, ["--nic", sock, "--nic-port", str(port)] + (["--board", a.board] if a.board else []))
        try:
            if not c.expect(PROMPT, 60):
                sys.exit("FAIL  boots to the prompt")
            p = Peer(sock)
            ip = switch_ip(c)
            test_nic.SWITCH_IP, test_nic.PEER_IP = ip_bytes(ip), ip_bytes(peer_ip(ip))
            test_nic.SWITCH_MAC = bytes.fromhex(boot_mac(c).replace(":", ""))
            yield c, p
        finally:
            c.close()


def ping(data=b""):
    """The frame of a ping to the switch, and what tells the answer to it from
    that to any other one."""
    echo = struct.pack("!BBHHH", 8, 0, 0, 0x1234, next(numbers)) + data
    return (eth(test_nic.SWITCH_MAC, 0x0800, ipv4(1, echo[:2] + struct.pack("!H", 0xffff ^ csum(echo)) + echo[4:])),
            lambda f: f[12:14] == b"\x08\x00" and f[23] == 1 and f[34] == 0 and f[38:42] == echo[4:8])


def answers(p):
    """The frame that answers a ping, or None."""
    frame, answer = ping()

    def ask():
        p.send(frame)
        return p.reply(0x0800, answer, timeout=1)
    return until(ask)


def runs_on(c, p):
    """Whether the switch answers a ping and is still in the same run. Some
    firmware's watchdog ends a hang: it answers again then, after a boot."""
    if answers(p) is None:
        return False
    switch_ip(c)			# what the console has said meanwhile is in its log now
    return c.log.count(b"Setting MAC to:") == 1


def segment(port, seq, ack, flags, data=b"", options=b"", words=None, urgent=0):
    """The frame with a TCP segment for the switch's web server. `words` is how
    long it says its header is, in units of 4 bytes, if that isn't the truth."""
    t = struct.pack("!HHIIBBHHH", port, 80, seq, ack, (5 + len(options) // 4 if words is None else words) << 4, flags,
                    4096, 0, urgent) + options + data
    pseudo = test_nic.PEER_IP + test_nic.SWITCH_IP + struct.pack("!BBH", 0, 6, len(t))
    return eth(test_nic.SWITCH_MAC, 0x0800, ipv4(6, t[:16] + struct.pack("!H", 0xffff ^ csum(pseudo + t)) + t[18:]))


def hears(p, want=lambda s: True):
    """The next Segment from the web server that is wanted, or None."""
    found = []

    def wanted(f):
        if f[23] == 6:
            t = f[34:14 + struct.unpack("!H", f[16:18])[0]]
            s = Segment(*struct.unpack("!2xHII", t[:12]), t[13], t[(t[12] >> 4) * 4:])
            found[:] = [s] if want(s) else []
        return found
    return until(lambda: p.reply(0x0800, wanted, timeout=0.05)) and found[0]


class Call:
    """A TCP connection to the switch's web server. The switch has room for
    one: hang up before the next call. `seq` stays at our first byte."""
    ports = itertools.count(40000)

    def __init__(self, p, options=MSS, data=b""):
        self.p, self.port, self.seq, self.ack = p, next(Call.ports), 1000, 0
        self.say(SYN, data, options=options)
        r = self.hears()
        self.seq, self.open = 1001, bool(r) and r.flags == SYN | ACK and r.ack == 1001
        if self.open:
            self.ack = (r.seq + 1) & 0xffffffff
            self.say(ACK)

    def say(self, flags, data=b"", **odd):
        self.p.send(segment(self.port, self.seq, self.ack, flags, data, **odd))

    def hears(self, want=lambda s: True):
        return hears(self.p, lambda s: s.port == self.port and want(s))

    def taken(self, s):
        """How many of our bytes a segment from the switch says it has."""
        return (s.ack - self.seq) & 0xffffffff if s else None

    def hang_up(self):
        self.say(RST)

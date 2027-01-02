"""waits.py - waiting for a thing to happen, not for a time: how long it takes
depends on how busy the machine is.

    until(cond)              cond(), once it comes true, or after a minute
    becomes(read, want)      read(), once it says that, or after a minute
    settled(lab, ns, ip)     Open vSwitch does all that the firmware has set
"""
import os, time

import paths  # noqa: F401  (ovs-rtlpg's tools/ on sys.path)
from privovs import sudo

given_up = False


def until(cond, seconds=60):
    """What cond() says, asked again and again until that is true, for so many
    seconds at most. Once something never came, the test has failed, and it
    waits a tenth as long for the rest."""
    global given_up
    end = time.monotonic() + seconds / (10 if given_up else 1)
    while not (it := cond()):
        if time.monotonic() > end:
            given_up = True
            break
        time.sleep(0.05)
    return it


def becomes(read, want, seconds=60):
    """What read() says, asked until it is what's wanted, or what it said last"""
    said = []
    until(lambda: said.append(read()) or said[-1] == want, seconds)
    return said[-1]


def settled(lab, ns, ip):
    """Waits until Open vSwitch does what the firmware has been told so far.
    A host pings the switch: its namespace, and the switch's address. rtlsim
    sends the answer behind the rules, on the same connection, so Open vSwitch
    has them by then. Only an address that moves again has its new rules 5 ms
    later, and to start the ping takes longer than that. What Open vSwitch
    remembers of the old rules it forgets now."""
    if not until(lambda: sudo("ip", "netns", "exec", ns, "ping", "-q", "-c", "1", "-i", "0.2", "-w", "10", ip, check=False).returncode == 0):
        raise RuntimeError(f"the switch doesn't answer a ping from {ns} to {ip}")
    with open(os.path.join(lab.dir, "vswitchd.pid")) as f:
        lab.ovs.run("ovs-appctl", "-t", os.path.join(lab.dir, f"ovs-vswitchd.{f.read().strip()}.ctl"), "revalidator/purge")

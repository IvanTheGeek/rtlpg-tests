# rtlpg-tests

The tests of [RTLPlayground](https://github.com/sirmick/RTLPlayground)'s
firmware: the real image, unmodified, run in rtlsim, the RTL837x simulator of
[ovs-rtlpg](https://github.com/sirmick/ovs-rtlpg). The simulator stays a model
of the chip and the firmware stays firmware; what the firmware must do is here.

They came out of ovs-rtlpg's `tests/` with their history. ovs-rtlpg keeps the
simulator's own tests (the CPU, banking, the flash model, control mode).

## Both firmwares

The fork has three branches, and two command lines:

| Branch | CLI |
|---|---|
| `compact-layout`, `feat/sched` | the old commands: `vlan 10 2 3`, `pvid 2 10`, `lacp show`, JSON pages |
| `main` | the object model: `set vlan.10.members 2,3`, `apply`, `get state.lacp.port`, `POST /cli` |

The switch behaves the same either way, so the same test runs on both. A test
says what it wants in the old commands, and `lib/fwcli.py` types it in the
CLI the image has: as it is on an old image, as the `set`/`apply` lines on an
object-model one (it answers `get port.1.pvid`). Reads go the same way:
`fwcli.read("l2")` is `{path: value}` from either image. The mapping is
`oldnew/translate.py`, the one the old-vs-new harness compares images by.
If the firmware refuses a setting or doesn't answer at all, the test ends
there, with an error that says so.

## Running

Beside this checkout: an RTLPlayground checkout, built (`make MACHINE=SWGT024_V2_0_UNMANAGED LAYOUT=compact`),
and ovs-rtlpg with `make build/rtlsim`. Elsewhere: `RTLPG=` and `RTLSIM_OVS=`.

    make core       # no privilege: boot vs silicon, NIC, flows, resets, NIC ring, LACP, port status and speed, SFP cages, holds
    make net        # sudo + Open vSwitch: Linux in netns, switching, two switches, IGMP vs silicon
    make update     # sudo: a web update on a persistent flash, a power cut in it, and the settings after one
    make powercut   # a power cut at every step of a web install
    make flash      # the image matrix ($RTLSIM_IMAGES, RTLPlayground's make rtlsim-images)
    make vm         # the switch VM under QEMU
    make oldnew OLD=... NEW=...   # two images, the same scenarios, compared (oldnew/README.md)

Every test of a tier runs, and the tier fails if any did. `ci/run.sh RTLPG OVS [TIER...]`
is what RTLPlayground's CI runs.

The firmware of [RTLPlayground](https://github.com/RTLPlayground/firmware) itself
runs here too, as it is built there. It has the old commands and no loader, so there
is no boot image to name:

    make core net update vm FW_IMAGE=.../rtlplayground-v0.1.0-SWGT024_V2_0_UNMANAGED.bin FW_BOOT_IMAGE=

Its flash layout is the standard one (`lib/layout.py`): an update waits behind the
image, so `net/test_update.py` gives it a chip of 1 MB, once it has seen that it takes
none on the bench's 512 KB. A test of what a firmware hasn't got is skipped, and says so.

An update is from `FW_IMAGE` to itself, unless `FW_OLD=` names another image, say the
version that a switch has now. `make update FW_IMAGE=... FW_OLD=...` then saves a
setting of every kind there, installs `FW_IMAGE` from its web page, and compares where
each setting shows: the chip's registers and VLANs, the web pages, the console. It
installs `FW_OLD` again after that, and compares once more.

These tests are functional, not timing-faithful: rtlsim's flash and clock
aren't the chip's. A pass says the logic and the flash contents are right, not
that an update is safe on a real switch. The bench is the last gate.

## Layout

| Where | What |
|---|---|
| `lib/` | `paths.py` (where ovs-rtlpg and RTLPlayground are), `console.py` (what the firmware's console looks like: prompt, address, MAC, the switch-init write), `fwcli.py` (the two CLIs, and what a reply is; `test_fwcli.py` checks that), `waits.py` (waiting for a thing to happen, not for a time; `test_waits.py` is its own test) |
| `fw/` | the boot against silicon, LACP, what the firmware says of a port's link and what its speed and duplex setting does to it, when an SFP cage's port has one, what an update leaves of the saved settings, the NIC ring, the console ring, control mode's holds |
| `net/` | Linux against the firmware: TCP/IP, switching, topologies, an SFP cage that the firmware has off, IGMP, loop detection, uIP hardening, web update; `hardware/` the same probes for a real switch |
| `fabric/` | the flows the firmware's configurations compile to, against goldens |
| `flash/` | installs, power cuts, the loader, standard to compact, PoE |
| `oldnew/` | the old-vs-new harness and its translation table |
| `vm/` | the switch VM booting the image |
| `ci/run.sh` | the tiers, as CI runs them |

## Licence

MIT (`LICENSE`).

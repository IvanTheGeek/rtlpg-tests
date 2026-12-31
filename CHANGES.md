# What this branch adds to sirmick's main

The tests are [sirmick's](https://github.com/sirmick/rtlpg-tests). This branch, `main-itg`, is their `main` (`41b4f38`)
with the changes below, each on a branch of its own. It goes with the simulator's branch of the same name, in
[IvanTheGeek/ovs-rtlpg](https://github.com/IvanTheGeek/ovs-rtlpg/blob/main-itg/CHANGES.md). The first thirty fail on
the simulator's `main`, which is what they are for.

| Change | Branch | Pull request |
|---|---|---|
| `net/test_loop_neighbour.py`: loop detection on two switches that one cable joins | `loop-neighbour` | [#1](https://github.com/sirmick/rtlpg-tests/pull/1) |
| `net/test_switching.py`: hosts stay known when Open vSwitch connects anew | `switching-reconnect` | [#2](https://github.com/sirmick/rtlpg-tests/pull/2) |
| `net/test_link_local.py`: BPDUs, LLDP and LACP frames go no further than the switch, which knows who sent them | `link-local` | |
| `net/test_port_states.py`: what a port passes and learns in each of spanning tree's states, and that the switch knows who is there once spanning tree opens the port | `learning-state` | |
| `net/test_port_states.py`: IGMP reports reach the firmware from a port that spanning tree has closed, and it drops them. RTLPlayground's from before 2026-11-09 doesn't, and fails that check | `closed-port-igmp`, on top of `learning-state` and `console-no-answer` | |
| `net/test_lag.py`: link aggregation, static and by LACP, between two switches and with a Linux bond | `lag` | |
| `net/test_lag.py` too: with one cable of a LAG pulled, the switch still knows who is behind it, and with both no longer. With LACP, which takes that port out of the LAG, a frame for a host that says nothing still arrives | `lag-link-down`, on top of `lag` | |
| `net/test_spare_cable.py`: two switches with two cables between them and spanning tree on: what the switch sends by itself leaves by the working cable alone, and the spare one takes over. And `oldnew`'s `config` scenario waits up to 10 s for an answer that comes later than before, since `stp on` holds the page's own port too | `spare-cable` | |
| `net/test_three_switches.py`: three switches in a row with spanning tree on: whichever end is the root, the other one stays in reach | `three-switches` | |
| `net/test_ring.py`: three switches in a ring with spanning tree on. It keeps one cable shut, and opens it when another one fails: no frame goes round, none comes twice, and everyone reaches everyone each time. The object-model firmware (`8f35283`), the compact one (`ac0a300`) and RTLPlayground's `main` (`7650269`) fail 2 to 5 of its 38 checks: a port that is shut for a change keeps the addresses that it learned, so that a switch looks for a silent host behind it, which the branch `crossbar-stp-clear-shut-ports` of [IvanTheGeek/firmware](https://github.com/IvanTheGeek/firmware) mends; and a port that was the way to the root a moment ago stays shut for up to 15 s though it is needed, which `crossbar-stp-old-root-port` mends | `ring`, on top of `three-switches` | |
| `net/test_ring_root.py`: a ring of three switches loses its root, which is switched off, or gets a worse priority. No frame goes round meanwhile, nobody is cut off for more than 5 s, and the right end is shut in the end. The same three firmwares fail: the news of the old root goes round while every cable is open, and with it every broadcast, for 2 to 9 s. The branch `crossbar-stp-old-root-port` mends it. The ring itself is in `net/ring.py` now, for these tests | `ring-root`, on top of `ring` | |
| `net/test_ring_start.py`: spanning tree starts anew at one switch of the ring, with the cables in and a BPDU every 10 s. The same three firmwares say nothing until it is their turn, and there is a loop of about 7 s, which the branch `crossbar-stp-first-message` mends | `ring-start`, on top of `ring-root` | |
| `net/test_port_off.py`: a port switched off in the firmware is down, at both ends | `port-off` | |
| `fw/test_port_status.py`: the firmware says of a copper port's link what it is, on the console and by LLDP | `port-status` | |
| `fw/test_port_speed.py`: a port's speed and duplex setting changes its link, and the firmware lists what the other end offers; `net/test_port_off.py`: a port set to a speed that the other end doesn't have is down at both ends | `port-speed` | |
| `fw/test_sfp_port.py`, `net/test_cages.py`: an SFP cage's port has a link once the firmware has set its module up, and is down at both ends while its SerDes is off; `fw/test_boot.py` no longer wants it up before that. And `vm/test_vm.py`: a cage of the switch VM's that has a network card gets a module | `sfp-link`, on top of `port-speed` and `waits` | |
| `fw/test_sfp_port.py`, `net/test_cages.py`: ... and only at a speed that the cable's other end has, for a module of each speed and each speed that a port can be set to by hand | `sfp-speed`, on top of `sfp-link` | |
| `fw/test_sfp_unknown.py`: a module whose speed the firmware doesn't know, such as one for Fibre Channel, leaves the other cage's port alone, and on a board with an RTL8224 the chip's way to that. The object-model firmware (`8f35283`) and RTLPlayground's `main` (`7650269`) fail it: for such a module they write too large a value into the register that both cages share | `sfp-unknown`, on top of `sfp-link` | |
| `net/test_one_end_down.py`: a host behind a copper module, or on a port whose MAC the firmware forces down, keeps its link while the switch's port is down, and gets nothing through | `one-end-down`, on top of `sfp-speed` | |
| `fw/test_unsaved.py`: a restart forgets settings that nobody saved, and brings back those that were. And `net/test_mirror.py` has a restart, after which a mirror that nobody saved copies nothing | `restart` | |
| `net/test_counters.py`: the firmware's port counters, to the frame and the byte as the hosts have them | `port-counters` | |
| `net/test_link_down.py`: the switch forgets the addresses of a port whose cable is pulled, so that a computer that moves is reached, even one that sends a single frame as it comes up | `link-down` | |
| `fw/test_learned.py`: how many addresses a port has learned, as the firmware shows it | `learned-count` | |
| `net/test_limits.py`, and a case in `fabric/test_flows.py`: rate limits and storm control, with traffic | `limits`, on top of `lag`, `link-local` and `flow-goldens-more` | |
| `net/test_mirror.py`, and cases in `fabric/test_flows.py` and `vm/test_vm.py`: port mirroring, with traffic; 207 of its frames were sent to a switch with an RTL8372, too, and have to go the same ways | `mirror`, on top of `limits` | |
| `net/test_random.py`: every login to the web page, and every DHCP request, gets a new random number from the chip | `random-number` | |
| `fw/test_typing.py`: a long line typed at once comes into the CLI whole, and so does one typed at the first prompt; fails with a firmware from before the object model | `serial-speed` | |
| `net/test_topo.py` too: a cable between two switches that is pulled while Open vSwitch waits for its database is out for the firmware | `pulled-cable`, on top of `waits` | |
| `net/test_many_hosts.py`: the switch goes on while 2,000 hosts are learned at once, and while all are forgotten: Open vSwitch connects anew, their cable is pulled, and the rules for all of them go in the same moment | `read-while-sending`, on top of `waits` | |
| `net/test_one_step.py`: while a host sends to all and to another one, spanning tree closes and opens a third port, and eleven other settings come and go: no frame gets lost, however slowly the simulator tells Open vSwitch of it. And Open vSwitch has the right rules in the end when it refuses them once, or gives up on them | `rules-at-once`, on top of `waits` | |
| `net/test_stp_news.py`: a switch passes a changed way to the root on at once, and what the hold count keeps back in the next second. The object-model firmware (`8f35283`), the compact one (`ac0a300`) and RTLPlayground's `main` (`7650269`) fail 8 of its 12 checks: they wait for their next regular BPDU, 10 s at most here. In a ring the others go by the old news meanwhile, and that makes loops. The branches `crossbar-stp-news-at-once` and `crossbar-stp-held-back` of [IvanTheGeek/firmware](https://github.com/IvanTheGeek/firmware) mend it | `stp-news`, on top of `waits` | |
| `lib/waits.py`: the tests with real hosts wait for a sign that a thing is done, not for a time, which a busy machine lets pass; `net/test_net.py`, `test_switching.py` and `test_topo.py`, too. With 40 tests at once, 1 of 118 runs failed though nothing was wrong, 11 when each also stood still for up to 0.9 s now and then, and 14 with a simulator several times slower. Now it is 0, 1 and 0, and that one was an Open vSwitch that missed a link's change, which it no longer does with `pulled-cable` | `waits`; most branches with a test in `net/` go on top of it | |
| `net/test_loop.py` runs in `make net`, and works on the object-model firmware, whose web UI has no `/loop.json` | `loop-test` | |
| `net/test_update.py`: the upload stops halfway until the firmware has confirmed its boot, as rtlsim's flash trace shows; it went by the clock, and on a busy machine it failed 6 times of 40 | `update-confirm` | |
| `net/test_uip_hardening.py`, `test_cve_2020_17437.py`, `test_tcp_data_offset.py` and `test_mac_boot.py` run in `make core`: crafted TCP packets that once hung the firmware or had it read past its memory, and a saved MAC with ARP arriving at the boot. They go by the switch's answer now, and notice more. The older firmware fails 4 of the 21 checks: it still has those faults | `attack-tests`, on top of `waits` | |
| `lib/fwcli.py`: a command's answer ends at its first prompt. When the firmware said something right behind it, of a link or of spanning tree, the test waited 10 s for another prompt, in vain | `console-prompt` | |
| `lib/fwcli.py`: a test ends with an error, which says why, when the firmware doesn't answer a command or refuses a setting. It went on as if nothing was wrong | `console-no-answer`, on top of `console-prompt` | |
| `fw/test_boot.py` waits for the module's diagnostics too: on a busy machine it failed 25 times of 40 | `test-boot-ddm` | |
| `fw/test_boot.py` hears all of the older firmware's `sfp` reply: it failed on right answers, at random with two SFP cages and always with one | `test-boot-waits` | |
| `fabric/golden`: the 8x's IGMP flows are today's, as the SWGT024's; `make core` failed there | `flow-goldens-8x` | |
| `fabric/golden`: expected flows for four more boards | `flow-goldens-more`, on top of `flow-goldens-8x` | |

Our changes are under the same MIT license as the rest ([LICENSE](LICENSE)).

Written and tested with Claude Opus 5.6.

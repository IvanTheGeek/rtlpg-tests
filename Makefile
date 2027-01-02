# rtlpg-tests - RTLPlayground's firmware, tested in rtlsim.
#
#   make TIER [RTLPG=...] [RTLSIM_OVS=...] [FW_MACHINE=... FW_BOARD=...]
#
# RTLPG is a built RTLPlayground checkout, RTLSIM_OVS an ovs-rtlpg checkout
# with build/rtlsim (lib/paths.py: both default to the checkout beside this
# one). Every test of a tier runs, and the tier fails if any did.
#
# A test drives the image in the CLI it has: an object-model image (main) is
# asked `get`, takes `set`/`apply`, and an older one (compact-layout,
# feat/sched) its own commands. oldnew/translate.py has the mapping.

RTLPG ?= $(abspath ../RTLPlayground)
RTLSIM_OVS ?= $(abspath ../ovs-rtlpg)
RTLSIM ?= $(RTLSIM_OVS)/build/rtlsim
export RTLPG RTLSIM_OVS RTLSIM
PY = python3

# The firmware: the newest compact build of FW_MACHINE, and its boot image.
# Another machine needs its board file, e.g. the 8x:
#   make core FW_MACHINE=KEEPLINK_KP_9000_9XHPML_V1_2 FW_BOARD=$(RTLSIM_OVS)/boards/keeplink_kp_9000_9xhpml_v1_2.json
FW_MACHINE ?= SWGT024_V2_0_UNMANAGED
FW_IMAGE ?= $(firstword $(shell ls -t $(RTLPG)/output/$(FW_MACHINE)-compact/rtlplayground-v*-compact.bin 2>/dev/null))
FW_BOOT_IMAGE ?= $(firstword $(shell ls -t $(RTLPG)/output/$(FW_MACHINE)-compact/rtlplayground-boot-v*-compact.bin 2>/dev/null))
FW_BOARD ?=
FWB = $(if $(FW_BOARD),--board $(FW_BOARD))
# The version that an update to FW_IMAGE starts from, such as the one a switch has (update, powercut)
FW_OLD ?= $(FW_IMAGE)

# run each test in $(1), then fail if any did
define each
	@fails=0; for t in $(1); do echo "+ $$t"; $(PY) $$t || { fails=$$((fails + 1)); echo "FAILED: $$t"; }; done; \
	echo "$@: $$fails failed"; [ $$fails -eq 0 ]
endef

.PHONY: unit core net update powercut flash vm oldnew oldnew-checks need-image

need-image:
	@test -n "$(FW_IMAGE)" || { echo "no firmware image: build RTLPlayground ($(RTLPG)) or set FW_IMAGE"; exit 2; }

# The harness's own tests, no rtlsim
unit:
	$(call each,oldnew/test_known.py oldnew/test_translate.py oldnew/test_bench.py lib/test_fwcli.py lib/test_waits.py)

# No privilege, no image matrix: the boot against silicon, the NIC, L2 ageing,
# the flow goldens, an install's resets, the NIC ring, LACP, how soon spanning
# tree sees a changed link, whether the board file has the firmware's ports,
# cages and flash, what the firmware says of a port's link and what its speed
# setting does to it, when an SFP cage's port has one and how the web page
# sets its speed (with node), a module of a speed that the firmware doesn't
# know, how many addresses a port has learned, whether the right ones are
# forgotten, which one the page's delete button takes, that a look at them
# deletes none, those in the chip's 64 extra places, a long line typed at the
# console, crafted packets that once hung the firmware or had it read past its
# memory or past the packet's end, a saved MAC with ARP arriving at the boot,
# what a restart forgets, and control mode's holds on the boot image
core: need-image unit
	$(call each,"fw/test_boot.py $(FW_IMAGE) $(FWB)" "net/test_nic.py $(FW_IMAGE) $(FWB)" \
		"net/test_l2_age.py $(FW_IMAGE) $(FWB)" "fabric/test_flows.py $(FW_IMAGE) $(FWB)" \
		"flash/test_boot0.py $(FW_IMAGE) $(FWB)" "fw/test_nic_ring.py $(FW_IMAGE) $(FWB)" \
		"fw/test_lacp.py $(FW_IMAGE) $(FWB)" "fw/test_stp_link.py $(FW_IMAGE) $(FWB)" \
		"fw/test_board.py $(FW_IMAGE) $(FWB)" "fw/test_port_status.py $(FW_IMAGE) $(FWB)" \
		"fw/test_port_speed.py $(FW_IMAGE) $(FWB)" "fw/test_sfp_port.py $(FW_IMAGE) $(FWB)" \
		"fw/test_sfp_unknown.py $(FW_IMAGE) $(FWB)" "fw/test_page.py $(FW_IMAGE) $(FWB)" \
		"fw/test_learned.py $(FW_IMAGE) $(FWB)" "fw/test_forget.py $(FW_IMAGE) $(FWB)" "fw/test_l2_delete.py $(FW_IMAGE) $(FWB)" \
		"fw/test_l2_after_group.py $(FW_IMAGE) $(FWB)" "fw/test_l2_more_places.py $(FW_IMAGE) $(FWB)" \
		"fw/test_typing.py $(FW_IMAGE) $(FWB)" \
		"net/test_uip_hardening.py $(FW_IMAGE) $(FWB)" "net/test_cve_2020_17437.py $(FW_IMAGE) $(FWB)" \
		"net/test_tcp_data_offset.py $(FW_IMAGE) $(FWB)" "net/test_packet_length.py $(FW_IMAGE) $(FWB)" \
		"net/test_mac_boot.py $(FW_IMAGE) $(FWB)" \
		"fw/test_unsaved.py $(FW_IMAGE) $(FWB)" \
		$(if $(FW_BOOT_IMAGE),"fw/test_holds.py $(FW_BOOT_IMAGE) $(FWB)"))

# Linux in a network namespace against the firmware (sudo, OVS): over a tap and
# over OVS, switching, 2,000 hosts at once, spanning tree's port states, a loop
# that only learns, how soon spanning tree passes its news on and that it asks
# before it passes old news on, a
# cable that moves to another port, two switches cabled, with one cable or with
# a spare one, IGMP snooping against silicon, and that the Linux bridge it is
# compared with by hand is ready at once, loop detection, on one switch and on
# two neighbours, frames for the neighbour alone (BPDUs, LLDP, LACP), link
# aggregation, a port switched off, an SFP cage that the firmware has off, a
# port down at its own end alone, the speed that both ends of a cable are set to,
# the port counters against the hosts', rate limits and storm control, port
# mirroring, a setting that loses no frame it doesn't concern, a port that is
# shut before anybody hears of it, the random number
# in logins and DHCP, and three switches, in
# a row and in a ring, also one that loses its root, one with bridges of Open
# vSwitch in it, or where spanning tree starts with the cables in
net: need-image
	$(call each,"net/test_net.py $(FW_IMAGE) --via tap" "net/test_net.py $(FW_IMAGE) --via ovs" \
		"net/test_switching.py $(FW_IMAGE)" "net/test_many_hosts.py $(FW_IMAGE)" "net/test_port_states.py $(FW_IMAGE)" \
		"net/test_two_ports.py $(FW_IMAGE)" "net/test_stp_news.py $(FW_IMAGE)" \
		"net/test_topo.py $(FW_IMAGE)" "net/test_igmp.py $(FW_IMAGE)" "net/test_linux_bridge.py" \
		"net/test_loop.py $(FW_IMAGE)" "net/test_loop_neighbour.py $(FW_IMAGE)" "net/test_link_local.py $(FW_IMAGE)" \
		"net/test_spare_cable.py $(FW_IMAGE)" "net/test_three_switches.py $(FW_IMAGE)" "net/test_ring.py $(FW_IMAGE)" \
		"net/test_ring_root.py $(FW_IMAGE)" "net/test_ring_start.py $(FW_IMAGE)" \
		"net/test_ring_ovs.py $(FW_IMAGE)" "net/test_ring_ovs.py $(FW_IMAGE) --two" \
		"net/test_ring_ovs.py $(FW_IMAGE) --priority" \
		"net/test_lag.py $(FW_IMAGE)" "net/test_lag.py $(FW_IMAGE) --bond" "net/test_port_off.py $(FW_IMAGE)" \
		"net/test_cages.py $(FW_IMAGE)" "net/test_one_end_down.py $(FW_IMAGE)" "net/test_both_ends.py $(FW_IMAGE)" \
		"net/test_counters.py $(FW_IMAGE)" "net/test_link_down.py $(FW_IMAGE)" "net/test_limits.py $(FW_IMAGE)" \
		"net/test_mirror.py $(FW_IMAGE)" "net/test_one_step.py $(FW_IMAGE)" "net/test_shut_port.py" \
		"net/test_random.py $(FW_IMAGE)")

# A web update on a persistent flash, a power cut in the install (sudo; ~1.5
# min); what it leaves of the saved settings, from FW_OLD and back (no sudo; ~1.5 min)
update: need-image
	$(call each,"net/test_update.py $(FW_IMAGE) $(FWB)" "fw/test_update_keeps.py $(FW_IMAGE) --old $(FW_OLD) $(FWB)")

# A power cut at every step of a web install (no sudo; minutes, in parallel)
powercut: need-image
	$(PY) flash/test_powercut.py $(FW_IMAGE) --old $(FW_OLD)

# The image matrix ($RTLSIM_IMAGES; RTLPlayground's make rtlsim-images):
# PoE, standard -> compact, the loader, a web update through the loader
flash:
	$(call each,flash/test_pse.py flash/test_migrate.py flash/test_loader.py flash/test_loader_update.py)

# The switch VM (ovs-rtlpg's tools/vm) booting the image under QEMU, no root
vm: need-image
	$(MAKE) -C $(RTLSIM_OVS) vm FW_IMAGE=$(FW_IMAGE)
	$(PY) vm/test_vm.py

# Old vs new (oldnew/README.md): OLD and NEW boot images, compared on
# results; NEW_OM names the objects compared by value (oldnew/translate.py)
OLD ?= $(FW_BOOT_IMAGE)
NEW ?= $(OLD)
oldnew:
	$(PY) oldnew/oldnew.py --old $(OLD) --new $(NEW) $(if $(BOARD),--board $(BOARD)) \
		$(if $(EXPECT),--expect $(EXPECT)) $(if $(ONLY),--only $(ONLY)) \
		$(if $(NEW_PAYLOAD),--new-payload $(NEW_PAYLOAD)) $(if $(CHECKS),--checks) \
		$(if $(KNOWN),--known $(KNOWN)) $(if $(NEW_OM),--new-om $(NEW_OM)) $(if $(OLD_OM),--old-om $(OLD_OM))
oldnew-checks:
	$(PY) oldnew/checks.py --image $(NEW) $(if $(BOARD),--board $(BOARD)) $(if $(ONLY),--only $(ONLY)) \
		$(if $(KNOWN),--known $(KNOWN)) $(if $(NEW_OM),--om $(NEW_OM))

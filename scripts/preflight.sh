#!/usr/bin/env bash
# preflight.sh: check that this host can run ranlab.
#
# Usage: ./scripts/preflight.sh        (no root needed)
#        sudo ./scripts/preflight.sh   (also checks the host network namespace)
#
# Each check prints PASS, WARN or FAIL. The script exits 1 if any check FAILs.
# Checks 4-7 create throwaway objects named rlpf-*; they are always removed,
# even if a check fails or you press Ctrl-C.
#
# Without root, checks 4-7 run inside a private user + network namespace
# (unshare --user --map-root-user --net). There we act as root over a network
# stack of our own, which proves the kernel features work without touching the
# host's interfaces. It cannot prove ranlabd will have CAP_NET_ADMIN on the host.

# -e: stop on an unhandled error. -u: using an unset variable is an error.
# -o pipefail: a pipeline fails if any command in it fails, not just the last.
set -euo pipefail

# ---------- names of everything we create (all prefixed rl, per the README) ----------
BR=rlpf-br0     # throwaway bridge
VA=rlpf-va      # veth end attached to the bridge
VB=rlpf-vb      # its peer
VLAN_IF=rlpf-vb.100
NS=rlpf-ns      # throwaway network namespace

# ---------- output helpers ----------
if [[ -t 1 ]]; then   # colours only when printing to a terminal, not to a file or CI log
	GREEN=$'\e[32m' YELLOW=$'\e[33m' RED=$'\e[31m' RESET=$'\e[0m'
else
	GREEN='' YELLOW='' RED='' RESET=''
fi
FAILS=0
WARNS=0

pass() { printf '%sPASS%s  %s\n' "$GREEN" "$RESET" "$*"; }
warn() { printf '%sWARN%s  %s\n' "$YELLOW" "$RESET" "$*"; WARNS=$((WARNS + 1)); }
fail() { printf '%sFAIL%s  %s\n' "$RED" "$RESET" "$*"; FAILS=$((FAILS + 1)); }

# ---------- cleanup: runs on every exit path ----------
cleanup() {
	# Deleting one end of a veth deletes its peer, and deleting the bridge
	# detaches its ports. "|| true" because most of these won't exist.
	ip link del "$VA" 2>/dev/null || true
	ip link del "$BR" 2>/dev/null || true
	ip netns del "$NS" 2>/dev/null || true
}
trap cleanup EXIT INT TERM
cleanup   # also remove leftovers from an earlier run that was killed

# RL_PREFLIGHT_USERNS=1 means we are the child copy running inside unshare (see main).
IN_USERNS=${RL_PREFLIGHT_USERNS:-0}
is_root() { [[ $EUID -eq 0 ]]; }
need_root() {
	if ! is_root; then
		fail "$1: needs root (run with sudo)"
		return 1
	fi
}

# ---------- 1. architecture ----------
check_arch() {
	local arch
	arch=$(uname -m)
	case "$arch" in
	aarch64 | arm64) pass "architecture: $arch (build images for linux/arm64)" ;;
	x86_64) pass "architecture: $arch (build images for linux/amd64)" ;;
	*) warn "architecture: $arch (untested)" ;;
	esac
}

# ---------- 2. docker engine ----------
check_docker() {
	if ! command -v docker >/dev/null; then
		fail "docker: CLI not installed"
		return
	fi
	local info
	if ! info=$(docker info --format '{{.ServerVersion}} {{.Architecture}}' 2>&1); then
		fail "docker: daemon not reachable ($info)"
		return
	fi
	# podman-docker also answers to "docker"; ranlab needs the real Docker Engine API.
	# Platform.Name is empty on distro (Moby) builds, so look at the component names:
	# Docker reports "Engine", Podman reports "Podman Engine".
	local components
	components=$(docker version --format '{{range .Server.Components}}{{.Name}};{{end}}' 2>/dev/null || true)
	if [[ $components == *Podman* ]]; then
		fail "docker: the server is Podman, not Docker Engine (install moby-engine or docker-ce)"
	elif [[ $components == *Engine* ]]; then
		pass "docker: Docker Engine $info"
	else
		fail "docker: cannot identify the server (components: '${components:-none}')"
	fi
}

# ---------- 3. kernel modules ----------
check_modules() {
	local m builtin_list="/lib/modules/$(uname -r)/modules.builtin"
	for m in bridge veth 8021q sch_netem af_packet; do
		if [[ -d /sys/module/$m ]]; then
			pass "module $m: loaded"
		elif grep -q "/$m.ko" "$builtin_list" 2>/dev/null; then
			pass "module $m: built into the kernel"
		elif modinfo "$m" >/dev/null 2>&1; then
			pass "module $m: available (loads on first use)"
		else
			fail "module $m: not found for kernel $(uname -r)"
		fi
	done
}

# ---------- 4. bridge with VLAN filtering ----------
check_vlan_filtering() {
	need_root "vlan filtering" || return 0
	# Each step is in an "if !" so a failure reports FAIL instead of killing the script (set -e).
	if ! ip link add "$BR" type bridge vlan_filtering 1 2>/dev/null; then
		fail "vlan filtering: cannot create a bridge with vlan_filtering 1"
		return
	fi
	if ! ip link add "$VA" type veth peer name "$VB" 2>/dev/null; then
		fail "vlan filtering: cannot create a veth pair"
		return
	fi
	ip link set "$VA" master "$BR"
	ip link set "$VA" up
	ip link set "$BR" up
	# Access-port style membership: VLAN 100, untagged, and the port's default (PVID).
	bridge vlan del dev "$VA" vid 1
	if ! bridge vlan add dev "$VA" vid 100 pvid untagged; then
		fail "vlan filtering: cannot add VLAN 100 to a bridge port"
		return
	fi
	# Capture output first, then grep: "cmd | grep -q" can trip pipefail when grep exits early.
	local vlans
	vlans=$(bridge vlan show dev "$VA")
	if ! grep -q '100' <<<"$vlans"; then
		fail "vlan filtering: VLAN 100 not listed on the port"
		return
	fi
	# 8021q: a tagged sub-interface, the way a node on a trunk port sees fh0.100.
	if ! ip link add link "$VB" name "$VLAN_IF" type vlan id 100 2>/dev/null; then
		fail "vlan filtering: bridge OK, but cannot create an 802.1Q sub-interface (8021q)"
		return
	fi
	pass "vlan filtering: bridge port on VLAN 100 and an 802.1Q sub-interface both work"
}

# ---------- 5. netem ----------
check_netem() {
	need_root "netem" || return 0
	if ! command -v tc >/dev/null; then
		fail "netem: 'tc' not installed (dnf install iproute-tc)"
		return
	fi
	# Reuses the veth from check 4; create it if that check failed early.
	ip link show "$VA" >/dev/null 2>&1 || ip link add "$VA" type veth peer name "$VB"
	if tc qdisc add dev "$VA" root netem delay 1ms 0.1ms loss 0% 2>/dev/null &&
		tc qdisc del dev "$VA" root 2>/dev/null; then
		pass "netem: added and removed a delay/jitter qdisc"
	else
		fail "netem: cannot add a netem qdisc (sch_netem missing?)"
	fi
}

# ---------- 6. AF_PACKET ----------
check_af_packet() {
	need_root "af_packet" || return 0
	if ! command -v python3 >/dev/null; then
		warn "af_packet: python3 not found, cannot test (needs root or CAP_NET_RAW)"
		return
	fi
	if python3 -I -c 'import socket; socket.socket(socket.AF_PACKET, socket.SOCK_RAW).close()' 2>/dev/null; then
		pass "af_packet: raw packet socket opened"
	else
		fail "af_packet: cannot open a raw packet socket"
	fi
}

# ---------- 7. network namespaces ----------
check_netns() {
	need_root "netns" || return 0
	if ((IN_USERNS)); then
		# "ip netns add" needs to write /run/netns, which the real root owns, so in
		# a user namespace we test with a nested, unnamed namespace instead.
		if unshare --net ip link set lo up 2>/dev/null; then
			pass "netns: created a nested network namespace"
		else
			fail "netns: cannot create a nested network namespace"
		fi
		return
	fi
	if ! ip netns add "$NS" 2>/dev/null; then
		fail "netns: cannot create a network namespace"
		return
	fi
	# Move the veth peer into it, the same way ranlab moves fh0 into a container.
	ip link show "$VB" >/dev/null 2>&1 || ip link add "$VA" type veth peer name "$VB"
	if ip link set "$VB" netns "$NS" && ip -n "$NS" link set "$VB" up; then
		pass "netns: created a namespace and moved a veth end into it"
	else
		fail "netns: namespace created, but cannot move an interface into it"
	fi
}

# ---------- 8. optional tools ----------
check_tools() {
	if command -v tshark >/dev/null; then
		pass "tshark: $(tshark --version 2>/dev/null | head -1)"
	else
		warn "tshark: not installed (optional: deep packet decode; dnf install wireshark-cli)"
	fi
	if docker buildx version >/dev/null 2>&1; then
		pass "buildx: $(docker buildx version | head -1)"
	else
		warn "buildx: not available (optional: multi-arch image builds)"
	fi
}

# Checks 4-7: run here if we are root, otherwise in a re-run copy of this
# script inside a user namespace, and count the FAIL lines it prints.
netlink_checks() {
	if is_root; then
		local where="host"
		((IN_USERNS)) && where="user namespace"
		echo "-- network checks (as root, $where) --"
		check_vlan_filtering
		check_netem
		check_af_packet
		check_netns
		return
	fi
	if ! command -v unshare >/dev/null; then
		fail "network checks: not root and 'unshare' is missing (run with sudo)"
		return
	fi
	local out
	# "|| true": the child exits 1 when a check fails; we count its FAIL lines instead.
	out=$(RL_PREFLIGHT_USERNS=1 unshare --user --map-root-user --net "$0" --netlink-only 2>&1) || true
	if [[ -z $out ]]; then
		fail "network checks: cannot create a user namespace (run with sudo)"
		return
	fi
	printf '%s\n' "$out"
	FAILS=$((FAILS + $(grep -c 'FAIL' <<<"$out" || true)))
}

main() {
	if [[ ${1:-} == --netlink-only ]]; then
		netlink_checks
		exit $((FAILS > 0))
	fi
	echo "ranlab preflight on $(hostname), kernel $(uname -r)"
	echo
	check_arch
	check_docker
	check_modules
	netlink_checks
	check_tools
	echo
	if ((FAILS > 0)); then
		echo "${RED}$FAILS check(s) failed${RESET}, $WARNS warning(s)."
		exit 1
	fi
	echo "${GREEN}All required checks passed${RESET}, $WARNS warning(s)."
}

main "$@"

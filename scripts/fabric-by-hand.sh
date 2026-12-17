#!/usr/bin/env bash
# fabric-by-hand.sh: build a ranlab-style lab with plain ip/bridge commands.
#
# Usage: ./scripts/fabric-by-hand.sh      (no root needed)
#
# It re-runs itself inside a private user + network + mount namespace, so every
# interface, bridge and namespace it creates disappears when it exits. Nothing
# touches the host network. docs/fabric-by-hand.md explains each step.
#
# Topology (all on one VLAN-filtering bridge, rlbr0):
#
#   node  port  mode    VLANs     address(es)
#   a     eth1  access  100       10.0.100.1
#   b     eth1  access  100       10.0.100.2
#   c     eth1  access  200       10.0.200.3, and 10.0.100.3 (a's subnet, on purpose)
#   d     eth1  trunk   100, 200  10.0.100.4 on eth1.100, 10.0.200.4 on eth1.200
#
# Expected: a<->b ok, a->c blocked (different VLAN), d reaches a on 100 and c on 200.

set -euo pipefail

if [[ ${RL_FABRIC_INNER:-0} != 1 ]]; then
	# Outer run: re-execute inside the private namespaces. --mount lets us put a
	# private tmpfs on /run, so "ip netns add" can create /run/netns/<name>.
	exec env RL_FABRIC_INNER=1 unshare --user --map-root-user --net --mount "$0" "$@"
fi

mount -t tmpfs none /run
mkdir -p /run/netns

step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
run() { printf '+ %s\n' "$*"; "$@"; }

step "1. Nodes: one network namespace per node (a container is the same thing)"
for n in a b c d; do run ip netns add "$n"; done

step "2. Switch: a bridge with VLAN filtering on"
run ip link add rlbr0 type bridge vlan_filtering 1
run ip link set rlbr0 up

# plug NODE: create a veth "cable"; the host end rl-NODE joins the bridge, the
# other end moves into the node's namespace and is named eth1 there.
plug() {
	local n=$1
	run ip link add "rl-$n" type veth peer name eth1 netns "$n"
	run ip link set "rl-$n" master rlbr0
	run ip link set "rl-$n" up
	run ip -n "$n" link set eth1 up
	run ip -n "$n" link set lo up
	# Every port starts in VLAN 1 untagged; remove it or all ports share VLAN 1.
	run bridge vlan del dev "rl-$n" vid 1
}

step "3. Cables: a veth pair per node, host end on the bridge"
for n in a b c d; do plug "$n"; done

step "4. Access ports: one VLAN, untagged at the node (pvid = default VLAN for untagged frames)"
run bridge vlan add dev rl-a vid 100 pvid untagged
run bridge vlan add dev rl-b vid 100 pvid untagged
run bridge vlan add dev rl-c vid 200 pvid untagged

step "5. Trunk port: several VLANs, tagged at the node"
run bridge vlan add dev rl-d vid 100
run bridge vlan add dev rl-d vid 200
# The node needs 802.1Q sub-interfaces to send and receive tagged frames.
run ip -n d link add link eth1 name eth1.100 type vlan id 100
run ip -n d link add link eth1 name eth1.200 type vlan id 200
run ip -n d link set eth1.100 up
run ip -n d link set eth1.200 up

step "6. Addresses"
run ip -n a addr add 10.0.100.1/24 dev eth1
run ip -n b addr add 10.0.100.2/24 dev eth1
run ip -n c addr add 10.0.200.3/24 dev eth1
# Also put c in a's subnet. Otherwise "a cannot reach c" would prove nothing: with
# different subnets and no route, the ping fails even if VLANs are broken.
run ip -n c addr add 10.0.100.3/24 dev eth1
run ip -n d addr add 10.0.100.4/24 dev eth1.100
run ip -n d addr add 10.0.200.4/24 dev eth1.200

step "7. The switch's VLAN table"
run bridge vlan show

step "8. Tests"
fails=0
expect() { # expect ok|blocked FROM TO_IP
	local want=$1 from=$2 to=$3 got
	# Forget earlier ARP attempts: after a blocked ping the entry stays INCOMPLETE and
	# is retried once a second, which can outlast this 1 s ping.
	ip -n "$from" neigh flush to "$to" 2>/dev/null || true
	if ip netns exec "$from" ping -c1 -W1 "$to" >/dev/null 2>&1; then got=ok; else got=blocked; fi
	if [[ $got == "$want" ]]; then
		printf 'PASS  %s -> %-11s %s\n' "$from" "$to" "$got"
	else
		printf 'FAIL  %s -> %-11s %s (expected %s)\n' "$from" "$to" "$got" "$want"
		fails=$((fails + 1))
	fi
}
expect ok a 10.0.100.2      # same VLAN (100), both access
expect blocked a 10.0.100.3 # same subnet, different VLAN: only the VLAN can block this
expect ok d 10.0.100.1      # trunk, tagged 100 -> access port on 100 (tag removed on the way out)
expect ok d 10.0.200.3      # trunk, tagged 200 -> access port on 200

# Control: move c to VLAN 100. If a can now reach c, the block above was the VLAN.
run bridge vlan del dev rl-c vid 200
run bridge vlan add dev rl-c vid 100 pvid untagged
expect ok a 10.0.100.3      # control: same VLAN now
run bridge vlan del dev rl-c vid 100
run bridge vlan add dev rl-c vid 200 pvid untagged

step "9. Watch the tags: capture on the host end of the trunk port while d pings a"
# -Z root: tcpdump normally drops to the unprivileged "tcpdump" user after opening
# the socket; that user does not exist inside our user namespace.
if command -v tcpdump >/dev/null; then
	tcpdump -Z root -l -i rl-d -e -n -c 2 icmp 2>/dev/null &
	cap=$!
	sleep 0.5
	ip netns exec d ping -c1 -W1 10.0.100.1 >/dev/null 2>&1 || true
	wait "$cap" || true
	echo "(\"vlan 100\" in the lines above: frames on the trunk carry the 802.1Q tag)"
	tcpdump -Z root -l -i rl-a -e -n -c 2 icmp 2>/dev/null &
	cap=$!
	sleep 0.5
	ip netns exec d ping -c1 -W1 10.0.100.1 >/dev/null 2>&1 || true
	wait "$cap" || true
	echo "(no vlan field above: the access port to a strips the tag)"
else
	echo "tcpdump not installed; skipping"
fi

echo
if ((fails)); then
	echo "$fails check(s) failed"
	exit 1
fi
echo "All checks passed. Leaving the namespaces removes everything."

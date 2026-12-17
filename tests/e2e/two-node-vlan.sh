#!/usr/bin/env bash
# End-to-end test: the README's Phase 1 acceptance test, with real containers.
#
#   tests/e2e/two-node-vlan.sh        (or: make e2e)
#
# Needs Docker, a release build of ranlab-netd, a static ranlab-init and sudo.
# Only ranlab-netd runs as root, exactly as in production; everything else,
# including `ranlab up`, runs as you and reaches netd through --allow-uid.
#
# Checks:
#   1. `ranlab up` starts three containers and wires them (1 switch, 3 ports)
#   2. ranlab-init in each container waited for eth1 before running its command
#   3. a <-> b on VLAN 100 works; a -> c (VLAN 200, but in a's subnet) is blocked
#   4. a second `ranlab up` changes nothing
#   5. `ranlab down` leaves no containers, no networks and no rl* links
# Cleanup runs on any exit, including failures and Ctrl-C.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
LAB_FILE=$ROOT/examples/labs/two-node-vlan.json
LAB=two-node-vlan
NETD=${RANLAB_NETD:-$ROOT/build/netd-release/ranlab-netd}
RANLAB=${RANLAB_CLI:-$ROOT/.venv/bin/ranlab}
export RANLAB_INIT_BINARY=${RANLAB_INIT_BINARY:-$ROOT/build/init-static/ranlab-init}

SUDO=sudo
[[ $(id -u) -eq 0 ]] && SUDO=

for f in "$NETD" "$RANLAB" "$RANLAB_INIT_BINARY"; do
	[[ -x $f ]] || {
		echo "missing $f (make netd PRESET=release, make venv, make init-static)" >&2
		exit 2
	}
done

WORK=$(mktemp -d "${TMPDIR:-/tmp}/ranlab-e2e.XXXXXX")
SOCK=$WORK/netd.sock
NETD_PID=
fails=0

cleanup() {
	set +e
	"$RANLAB" down "$LAB" --netd-socket "$SOCK" >/dev/null 2>&1
	if [[ -n $NETD_PID ]]; then
		$SUDO kill "$NETD_PID" 2>/dev/null
		wait "$NETD_PID" 2>/dev/null
	fi
	if [[ $fails -ne 0 && -s $WORK/netd.log ]]; then
		echo "--- ranlab-netd log ---"
		cat "$WORK/netd.log"
	fi
	rm -rf "$WORK"
}
trap cleanup EXIT
# A signal's default action kills bash without running the EXIT trap. Turning them
# into exits makes cleanup run on Ctrl-C, kill, a closed pipe (| head) or hangup.
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
trap 'exit 141' PIPE

step() { printf '\n== %s\n' "$*"; }
pass() { printf 'PASS  %s\n' "$*"; }
fail() {
	printf 'FAIL  %s\n' "$*"
	fails=$((fails + 1))
}
check() { # check "description" command...
	local what=$1
	shift
	if "$@"; then pass "$what"; else fail "$what"; fi
}
check_not() { # check_not "description" command...: passes when the command fails
	local what=$1
	shift
	if "$@"; then fail "$what"; else pass "$what"; fi
}

container() { echo "ranlab-$LAB-$1"; }
node_pid() { docker inspect -f '{{.State.Pid}}' "$(container "$1")"; }
# Runs a host command inside a node's network namespace (needs root).
in_node() {
	local n=$1
	shift
	$SUDO nsenter -t "$(node_pid "$n")" -n "$@"
}
pings() { # pings FROM IP: ping from inside the container itself
	in_node "$1" ip neigh flush to "$2" >/dev/null 2>&1 || true # see Phase 12 guide
	docker exec "$(container "$1")" ping -c1 -W2 "$2" >/dev/null 2>&1
}
# Output is captured before matching. `cmd | grep -q` is wrong under pipefail:
# grep -q exits at the first match, cmd may then die of SIGPIPE, and the
# pipeline reports failure although the text was found.
init_waited() { [[ $(docker logs "$(container "$1")" 2>&1) == *"interfaces ready"* ]]; }
init_is_pid1() {
	local cmdline
	cmdline=$(docker exec "$(container "$1")" cat /proc/1/cmdline | tr '\0' ' ')
	[[ $cmdline == "/ranlab/init -w eth1 -- sleep infinity "* ]]
}
has_lab_links() { [[ $(ip -d link show) == *"alias ranlab:$LAB/"* ]]; }

step "start ranlab-netd (root) on $SOCK"
# Ask for the sudo password now, in the foreground: a background job that reads
# the terminal is stopped by the kernel (SIGTTIN), so `sudo ... &` can't prompt.
if [[ -n $SUDO ]] && ! sudo -v; then
	echo "e2e: sudo is needed to start ranlab-netd" >&2
	exit 2
fi
$SUDO "$NETD" --socket "$SOCK" --allow-uid "$(id -u)" 2>"$WORK/netd.log" &
NETD_PID=$!
for _ in $(seq 50); do
	[[ -S $SOCK ]] && break
	sleep 0.1
done
if [[ ! -S $SOCK ]]; then
	fail "netd is listening"
	exit 1 # nothing else can work; cleanup prints the netd log
fi
pass "netd is listening"
head -1 "$WORK/netd.log"

step "ranlab up (first)"
"$RANLAB" up "$LAB_FILE" --netd-socket "$SOCK" | tee "$WORK/up1"
check "first up made 4 fabric changes" grep -q "4 fabric changes" "$WORK/up1"

step "ranlab-init waited for eth1 in every node"
for n in a b c; do
	check "$n: interfaces ready" init_waited "$n"
	check "$n: ranlab-init is PID 1, running the node's command" init_is_pid1 "$n"
done

step "addresses (c gets one in a's subnet too, so only the VLAN can block a -> c)"
in_node a ip addr add 10.0.100.1/24 dev eth1
in_node b ip addr add 10.0.100.2/24 dev eth1
in_node c ip addr add 10.0.200.3/24 dev eth1
in_node c ip addr add 10.0.100.3/24 dev eth1

step "VLAN checks"
check "a -> b (VLAN 100)" pings a 10.0.100.2
check "b -> a (VLAN 100)" pings b 10.0.100.1
check_not "a -> c blocked (VLAN 100 vs 200, same subnet)" pings a 10.0.100.3

step "ranlab up (second) changes nothing"
"$RANLAB" up "$LAB_FILE" --netd-socket "$SOCK" | tee "$WORK/up2"
check "second up: fabric unchanged" grep -q "fabric unchanged" "$WORK/up2"
check "same container PIDs" test "$(grep -o 'pid [0-9]*' "$WORK/up1")" = "$(grep -o 'pid [0-9]*' "$WORK/up2")"

step "ranlab down"
"$RANLAB" down "$LAB" --netd-socket "$SOCK"
check "no containers left" test -z "$(docker ps -aq --filter "label=io.ranlab.lab=$LAB")"
check "no networks left" test -z "$(docker network ls -q --filter "label=io.ranlab.lab=$LAB")"
check_not "no rl* links left" has_lab_links

echo
if [[ $fails -eq 0 ]]; then
	echo "e2e: all checks passed"
else
	echo "e2e: $fails check(s) failed"
	exit 1
fi

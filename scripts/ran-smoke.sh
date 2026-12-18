#!/usr/bin/env bash
# Smoke test of the 5G example packages without ranlab's fabric and without root:
# the three package images on plain Docker networks (one per lab VLAN, same
# addresses as examples/labs/ocudu-zmq.json), each run by its ran_node.py wrapper.
#
# Passes when the UE gets a PDU session and pings the UPF's gateway through the
# 5G tunnel: radio (ZMQ) -> gNB -> N3 (GTP-U) -> UPF.
#
#   scripts/ran-smoke.sh          needs scripts/ran-images.sh to have run
#   KEEP=1 scripts/ran-smoke.sh   leave the containers up (pass or fail) to look around;
#                                 remove them with: docker rm -f ranlab-ransmoke-{core,gnb,ue}
#                                 and docker network rm ranlab-ransmoke-{n2,n3,radio}
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
p=ranlab-ransmoke
work=$(mktemp -d "${TMPDIR:-/tmp}/ranlab-ransmoke.XXXXXX")

cleanup() {
  code=$?
  if [ "$code" -ne 0 ]; then
    for n in core gnb ue; do
      docker inspect "$p-$n" >/dev/null 2>&1 || continue
      echo "---- $n: errors, then the last 15 lines"
      docker logs "$p-$n" 2>&1 | sed 's/\x1b\[[0-9;]*m//g' | grep -E -m 20 'ERROR|FATAL|[Ee]rror:|[Ff]ailed' || true
      echo "..."
      docker logs --tail 15 "$p-$n" 2>&1 | sed 's/\x1b\[[0-9;]*m//g' || true
    done
  fi
  if [ -z "${KEEP:-}" ]; then
    docker rm -f "$p-core" "$p-gnb" "$p-ue" >/dev/null 2>&1 || true
    docker network rm "$p-n2" "$p-n3" "$p-radio" >/dev/null 2>&1 || true
  fi
  rm -rf "$work"
  exit "$code"
}
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }

# wait_log NAME REGEX SECONDS: until the container's output matches
wait_log() {
  local deadline=$((SECONDS + $3))
  # not grep -q: it exits at the first match, docker logs dies of SIGPIPE, and
  # with pipefail the pipeline then "fails" even though the line was there
  until docker logs "$p-$1" 2>&1 | grep -E "$2" >/dev/null; do
    [ "$SECONDS" -lt "$deadline" ] || fail "$1: no '$2' within $3 s"
    docker inspect -f '{{.State.Running}}' "$p-$1" 2>/dev/null | grep -q true || fail "$1 exited"
    sleep 1
  done
  echo "  ok  $1: $(docker logs "$p-$1" 2>&1 | grep -E -m1 -o "$2")"
}

# The package images, as `ranlab pkg build` + deploy would make them: the
# package's context plus the SDK in context/ranlab/.
for pkg in open5gs-core ocudu-gnb srsue; do
  ctx=$work/$pkg
  cp -r "$root/examples/nodes/$pkg/context" "$ctx"
  cp -r "$root/sdk/python/ranlab" "$ctx/ranlab"
  rm -rf "$ctx/ranlab/__pycache__"
  docker build -q -f "$root/examples/nodes/$pkg/Dockerfile" -t "$p/$pkg" "$ctx" >/dev/null \
    || fail "build $pkg (did scripts/ran-images.sh run?)"
done
echo "  ok  package images built"

# One network per lab VLAN. The gateway is .254 so .1 and .2 stay free for the nodes.
docker network create --subnet 10.53.1.0/24 --gateway 10.53.1.254 "$p-n2" >/dev/null
docker network create --subnet 10.53.2.0/24 --gateway 10.53.2.254 "$p-n3" >/dev/null
docker network create --subnet 10.53.3.0/24 --gateway 10.53.3.254 "$p-radio" >/dev/null

# run NAME PACKAGE CAPS FIRST-NET IP [NET IP ...]: no RAN_ADDR_* env, because
# Docker sets the addresses here (in a lab, the wrapper does).
run() {
  local name=$1 pkg=$2 caps=$3 net=$4 ip=$5
  shift 5
  local args=(--name "$p-$name" --hostname "$name" --network "$net" --ip "$ip")
  for c in ${caps//,/ }; do args+=(--cap-add "$c"); done
  docker create "${args[@]}" "$p/$pkg" python3 /opt/ran/ran_node.py >/dev/null
  while [ $# -gt 0 ]; do
    docker network connect --ip "$2" "$1" "$p-$name"
    shift 2
  done
  docker start "$p-$name" >/dev/null
}

run core open5gs-core NET_ADMIN "$p-n2" 10.53.1.2 "$p-n3" 10.53.2.2
wait_log core 'ngap_server\(\) \[10\.53\.1\.2\]:38412' 90
run gnb ocudu-gnb NET_ADMIN,SYS_NICE "$p-n2" 10.53.1.1 "$p-n3" 10.53.2.1 "$p-radio" 10.53.3.1
wait_log gnb 'Connection to AMF on [0-9.:]+ completed' 60
wait_log core 'gNB-N2 accepted\[10\.53\.1\.1\]' 10
run ue srsue NET_ADMIN,SYS_NICE "$p-radio" 10.53.3.2
wait_log ue 'Random Access Complete' 180
wait_log ue 'PDU Session Establishment successful\. IP: [0-9.]+' 120
wait_log core 'Registration complete' 10

ue_ip=$(docker logs "$p-ue" 2>&1 | grep -E -m1 -o 'successful\. IP: [0-9.]+' | grep -o '[0-9.]*$')
docker exec "$p-ue" ping -n -c 3 -W 3 -I tun_srsue 10.45.0.1 >"$work/ping" 2>&1 \
  || { cat "$work/ping"; fail "UE $ue_ip cannot ping the UPF gateway through the tunnel"; }
echo "  ok  ue ($ue_ip) pings 10.45.0.1 through the 5G user plane: $(grep -o '[0-9]* received' "$work/ping")"
echo "ran smoke passed"

#!/usr/bin/env bash
# The UI's live gates (Phases 24-26), against a real ranlab-api on a free port
# with a throwaway database. netd is scripts/fake-netd.py --dry-fabric: it needs
# no root and records veths and bridges instead of creating them. Everything else
# is real, including (Phase 26) a lab deployed in Docker whose dummy O-RU talks
# to the API through the SDK. Cleans up even on failure: the gate lab is
# destroyed, and any container left with its label is removed.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$(cd .. && pwd)
py="$root/.venv/bin/python"
tmp=$(mktemp -d)
pid=""
netd=""
gate_lab="ui-gate-$$"
cleanup() {
  if [[ -n "$pid" ]]; then
    curl -fsS -m 120 -X POST "$api/api/v1/labs/$gate_lab/destroy" >/dev/null 2>&1 || true
  fi
  for p in $pid $netd; do kill "$p" 2>/dev/null || true; wait "$p" 2>/dev/null || true; done
  left=$(docker ps -aq --filter "label=io.ranlab.lab=$gate_lab" 2>/dev/null || true)
  if [[ -n "$left" ]]; then docker rm -f $left >/dev/null || true; fi
  docker network rm "ranlab-$gate_lab" >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap cleanup EXIT

port=$("$py" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
api="http://127.0.0.1:$port"
"$py" "$root/scripts/fake-netd.py" --socket "$tmp/netd.sock" --dry-fabric \
  --lab "$root/examples/labs/two-node-vlan.json" 2>"$tmp/netd.log" &
netd=$!
RANLAB_AGENT_DIR="$tmp/agents" "$root/.venv/bin/ranlab" serve --port "$port" \
  --db "$tmp/ranlab.db" --netd-socket "$tmp/netd.sock" >"$tmp/api.log" 2>&1 &
pid=$!
for _ in $(seq 100); do
  curl -fsS "$api/api/v1/health" >/dev/null 2>&1 && break
  sleep 0.1
done
post() { curl -fsS -m "${3:-30}" -X POST -H "Content-Type: $2" --data-binary "@$1" "${@:4}"; }
post "$root/examples/labs/two-node-vlan.json" application/json 30 "$api/api/v1/labs" >/dev/null

# Phase 26: the dummy O-RU and SMO packages, and smo-alarms (no links: nothing
# for netd to wire) under a name of its own, deployed for real.
for p in dummy-oru dummy-smo; do
  "$root/.venv/bin/ranlab" pkg build -o "$tmp/$p.rlpkg" "$root/examples/nodes/$p" >/dev/null
  post "$tmp/$p.rlpkg" application/zip 60 "$api/api/v1/packages" >/dev/null
done
"$py" -I -c 'import json, sys
lab = json.load(open(sys.argv[1])); lab["name"] = sys.argv[2]
json.dump(lab, open(sys.argv[3], "w"))' "$root/examples/labs/smo-alarms.json" "$gate_lab" "$tmp/gate.json"
post "$tmp/gate.json" application/json 30 "$api/api/v1/labs" >/dev/null
echo "deploying $gate_lab (builds the package images the first time)..."
curl -fsS -m 900 -X POST "$api/api/v1/labs/$gate_lab/deploy" >/dev/null || {
  tail -40 "$tmp/api.log"
  exit 1
}

RANLAB_API_URL="$api" RANLAB_GATE_LAB="$gate_lab" npx vitest run tests/live.int.test.tsx || {
  tail -60 "$tmp/api.log"
  cat "$tmp/netd.log"
  exit 1
}

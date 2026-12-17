#!/usr/bin/env bash
# The UI's live gates (Phases 24-25): start a fake netd (scripts/fake-netd.py: no
# root, changes nothing) and ranlab-api on a free port with a throwaway database,
# create a lab, and run the live UI tests against them. Cleans up even on failure.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$(cd .. && pwd)
tmp=$(mktemp -d)
pid=""
netd=""
cleanup() {
  for p in $pid $netd; do kill "$p" 2>/dev/null || true; wait "$p" 2>/dev/null || true; done
  rm -rf "$tmp"
}
trap cleanup EXIT

port=$("$root/.venv/bin/python" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
api="http://127.0.0.1:$port"
"$root/.venv/bin/python" "$root/scripts/fake-netd.py" --socket "$tmp/netd.sock" \
  --lab "$root/examples/labs/two-node-vlan.json" 2>"$tmp/netd.log" &
netd=$!
RANLAB_AGENT_DIR="$tmp/agents" "$root/.venv/bin/ranlab" serve --port "$port" \
  --db "$tmp/ranlab.db" --netd-socket "$tmp/netd.sock" >"$tmp/api.log" 2>&1 &
pid=$!
for _ in $(seq 100); do
  curl -fsS "$api/api/v1/health" >/dev/null 2>&1 && break
  sleep 0.1
done
curl -fsS -X POST -H 'Content-Type: application/json' \
  --data-binary @"$root/examples/labs/two-node-vlan.json" "$api/api/v1/labs" >/dev/null
RANLAB_API_URL="$api" npx vitest run tests/live.int.test.tsx || {
  cat "$tmp/api.log" "$tmp/netd.log"
  exit 1
}

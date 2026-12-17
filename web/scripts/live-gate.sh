#!/usr/bin/env bash
# Phase 24 gate: start ranlab-api on a free port with a throwaway database, create
# a lab, and run the live UI test against it. Cleans up even when it fails.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$(cd .. && pwd)
tmp=$(mktemp -d)
pid=""
cleanup() {
  if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; fi
  rm -rf "$tmp"
}
trap cleanup EXIT

port=$("$root/.venv/bin/python" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
api="http://127.0.0.1:$port"
# No netd here: the labs page doesn't need one (health reports it as degraded).
RANLAB_AGENT_DIR="$tmp/agents" "$root/.venv/bin/ranlab" serve --port "$port" \
  --db "$tmp/ranlab.db" --netd-socket "$tmp/no-netd.sock" >"$tmp/api.log" 2>&1 &
pid=$!
for _ in $(seq 100); do
  curl -fsS "$api/api/v1/health" >/dev/null 2>&1 && break
  sleep 0.1
done
curl -fsS -X POST -H 'Content-Type: application/json' \
  --data-binary @"$root/examples/labs/two-node-vlan.json" "$api/api/v1/labs" >/dev/null
RANLAB_API_URL="$api" npx vitest run tests/live.int.test.tsx || { cat "$tmp/api.log"; exit 1; }

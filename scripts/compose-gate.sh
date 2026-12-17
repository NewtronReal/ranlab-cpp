#!/usr/bin/env bash
# Phase 29 gate: `docker compose up` gives a working ranlab: the images build,
# the UI is served, and a lab deploys, captures and decodes, through the same
# compose.yaml a user runs. The fabric is the dry stand-in (compose.dry.yaml),
# so no root and no host interfaces are involved.
#
# What it proves beyond the unit tests:
#   - the state directory trick: node containers get their agent socket from a
#     host path the API (inside its container) chose;
#   - ranlab-init is installed where nodes can mount it, and is static;
#   - netd's socket is shared between two containers, and capture rings cross
#     it as file descriptors (SCM_RIGHTS);
#   - tshark works in the image, running as nobody.
#
# Everything is cleaned up, also on failure: the compose project, its volume,
# the gate's image tags, lab containers and networks, and the state directory.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
project="ranlab-gate-$$"
lab="gate-$$"
port=${RANLAB_GATE_PORT:-18080}
state=$(mktemp -d "${TMPDIR:-/tmp}/ranlab-compose-gate.XXXXXX")
# A local registry name: the gate's images are never mistaken for (or pushed as) GHCR's.
export RANLAB_REGISTRY=ranlab-gate RANLAB_VERSION="gate-$$" RANLAB_STATE_DIR="$state" RANLAB_PORT="$port"
api="http://127.0.0.1:$port"

compose() { docker compose -p "$project" -f "$root/compose.yaml" -f "$root/compose.dry.yaml" "$@"; }

cleanup() {
    local status=$?
    if [ "$status" -ne 0 ]; then
        echo "--- compose logs ---" >&2
        compose logs --no-color --tail 60 >&2 || true
    fi
    docker ps -aq --filter "label=io.ranlab.lab=$lab" | xargs -r docker rm -f >/dev/null
    docker network ls -q --filter "label=io.ranlab.lab=$lab" | xargs -r docker network rm >/dev/null
    compose down -v --remove-orphans >/dev/null 2>&1 || true
    docker image rm -f "ranlab-gate/ranlab-api:$RANLAB_VERSION" >/dev/null 2>&1 || true
    # Files in the state directory belong to the API container's root. (Helper
    # containers run unlabeled: under SELinux a labeled one can't touch /tmp.)
    docker run --rm --security-opt label=disable -v "$state:/state" alpine:3.20 sh -c 'rm -rf /state/* /state/.[!.]*' \
        >/dev/null 2>&1 || true
    rmdir "$state" 2>/dev/null || echo "compose-gate: could not remove $state" >&2
    exit "$status"
}
trap cleanup EXIT

echo "building and starting ($project, state in $state)..."
compose up -d --build --wait --wait-timeout 120 >/dev/null

# The image's entrypoint installs ranlab-init into the state directory, where node
# containers can mount it from. (The dry stack turns init off, so check it here.)
docker run --rm --security-opt label=disable -v "$state:$state" -e RANLAB_STATE_DIR="$state" \
    "ranlab-gate/ranlab-api:$RANLAB_VERSION" --help >/dev/null
test -x "$state/bin/ranlab-init" || { echo "ranlab-init was not installed" >&2; exit 1; }
if docker run --rm --security-opt label=disable -v "$state/bin:/b:ro" alpine:3.20 sh -c \
    'apk add -q --no-cache file >/dev/null 2>&1; file /b/ranlab-init' | grep -q "dynamically linked"; then
    echo "ranlab-init in the image is not static" >&2
    exit 1
fi

RANLAB_API_URL="$api" GATE_LAB="$lab" GATE_STATE="$state" LAB_FILE="$root/examples/labs/two-node-vlan.json" \
    python3 -I - <<'EOF'
import json, os, subprocess, urllib.error, urllib.request

api, lab, state = os.environ["RANLAB_API_URL"], os.environ["GATE_LAB"], os.environ["GATE_STATE"]


def call(method, path, body=None, ctype="application/json"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(api + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read()
            return r.status, r.headers.get("Content-Type", ""), raw
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read()


def check(cond, what):
    if not cond:
        raise SystemExit(f"compose-gate: FAILED: {what}")
    print(f"  ok  {what}")


# The UI, from the API's own origin.
status, ctype, page = call("GET", "/")
check(status == 200 and ctype.startswith("text/html") and b'id="root"' in page, "UI index at /")
script = page.split(b'src="', 1)[1].split(b'"', 1)[0].decode()
status, ctype, _ = call("GET", script)
check(status == 200 and "javascript" in ctype, f"UI script {script}")

status, _, raw = call("GET", "/api/v1/health")
health = json.loads(raw)
check(status == 200 and health["docker"] == "ok" and health.get("netd") == "ok", f"health {health}")

doc = json.load(open(os.environ["LAB_FILE"]))
doc["name"] = lab
check(call("POST", "/api/v1/labs", doc)[0] == 201, "lab created")
status, _, raw = call("POST", f"/api/v1/labs/{lab}/deploy")
check(status == 200, f"lab deployed ({status} {raw[:200]!r})")

topo = json.loads(call("GET", f"/api/v1/labs/{lab}/topology")[2])
check(topo["status"] == "deployed", "status deployed")
check(all(li["present"] for li in topo["links"]), "netd (dry) reports every port present")

# The agent socket: chosen by the API inside its container, bind-mounted into the
# node by Docker from the host. Only the same-path state directory makes it work.
name = next(n["container"]["name"] for n in topo["nodes"] if n["name"] == "a")
inspect = json.loads(subprocess.run(["docker", "inspect", name], capture_output=True,
                                    check=True, text=True).stdout)[0]
sources = [m["Source"] for m in inspect["Mounts"] if m["Destination"] == "/run/ranlab"]
check(len(sources) == 1 and sources[0].startswith(state + "/agents/"), f"agent dir mount {sources}")
probe = subprocess.run(["docker", "exec", name, "test", "-S", "/run/ranlab/agent.sock"])
check(probe.returncode == 0, "node a sees its agent socket at /run/ranlab/agent.sock")
# ...and can connect: a helper with the node's mounts and security options (the
# node image has no Unix-socket client). Under SELinux this needs label=disable,
# which the API, inside its container, only knows to set by asking the daemon.
opts = [a for o in inspect["HostConfig"]["SecurityOpt"] or [] for a in ("--security-opt", o)]
connect = ("import socket; s = socket.socket(socket.AF_UNIX); "
           "s.connect('/run/ranlab/agent.sock'); print('connected')")
probe = subprocess.run(["docker", "run", "--rm", "--network", "none", "--volumes-from", name, *opts,
                        "python:3.13-alpine", "python", "-c", connect], capture_output=True, text=True)
check(probe.returncode == 0, f"a container like node a connects to it {opts} {probe.stderr[-200:]}")

# Capture rings cross the netd socket as file descriptors, then tshark decodes.
status, _, raw = call("GET", f"/api/v1/labs/{lab}/nodes/a/ports/eth1/packets?limit=5")
check(status == 200 and json.loads(raw)["packets"], "packets from the ring (fd passing)")
status, _, raw = call("GET", f"/api/v1/labs/{lab}/nodes/a/ports/eth1/decode?last=6&filter=icmp")
frames = json.loads(raw).get("frames", []) if status == 200 else []
check(status == 200 and frames and "icmp" in frames[0]["layers"], f"tshark decode ({status} {raw[:160]!r})")

check(call("POST", f"/api/v1/labs/{lab}/destroy")[0] == 200, "lab destroyed")
EOF

# The API runs as root in its container, so the decode above took the path that
# starts tshark as nobody (capture/tshark.py): it works there, not just in a test.
uid=$(compose exec -T api awk '/^Uid:/ {print $2}' /proc/1/status)
[ "$uid" = 0 ] || { echo "expected the API to run as root in its image, got uid $uid" >&2; exit 1; }
echo "  ok  the API runs as root, so tshark ran as nobody"
echo "compose gate passed"

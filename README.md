# ranlab

> Working name. Rename before the first public release.

An open-source lab for O-RAN node development. You describe nodes (O-RU, O-DU, PTP grandmaster, orchestrators, custom nodes) as packages, wire them onto VLAN-tagged switch ports, and watch each node's status, hook events and network traffic live.

![The fh-smoke demo lab: topology with live rates, the PTP grandmaster, the O-DU locked to it, per-port traffic, packages](docs/media/demo.gif)

*The demo lab (`examples/labs/fh-smoke.json`) in the UI. Recorded with `scripts/demo-capture.sh` on the root-free dry fabric, so the traffic is synthetic and the O-RU reports its fronthaul interface missing.*

**Status:** 0.5.0. The build plan is complete: run it with [Docker Compose](#run-it-with-docker-compose). See [CHANGELOG.md](CHANGELOG.md) for the release notes and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how it is built. [docs/phases/](docs/phases/README.md) explains, phase by phase, what was built, what broke, and how to debug it. This README remains the spec.

---

## Contents

1. [Goals and scope](#goals-and-scope)
2. [Architecture](#architecture)
3. [Open-core boundary and licensing](#open-core-boundary-and-licensing)
4. [Node package format](#node-package-format)
5. [Lab file format](#lab-file-format)
6. [Networking: VLANs and switching](#networking-vlans-and-switching)
7. [Traffic capture](#traffic-capture)
8. [Node SDK](#node-sdk)
9. [API discovery](#api-discovery)
10. [Control-plane API and events](#control-plane-api-and-events)
11. [Frontend](#frontend)
12. [Repo layout and tech stack](#repo-layout-and-tech-stack)
13. [Run it with Docker Compose](#run-it-with-docker-compose)
14. [Development environment (Asahi Linux, arm64)](#development-environment-asahi-linux-arm64)
15. [Roadmap](#roadmap)
16. [Risks and open decisions](#risks-and-open-decisions)
17. [Notes for coding agents](#notes-for-coding-agents)
18. [Prior art](#prior-art)

---

## Goals and scope

The core is a controller split into two processes ([ADR 0002](docs/adr/0002-cpp-python-split.md)): `ranlab-api`, an unprivileged Python service, and `ranlab-netd`, a small privileged C++ daemon. Together they read a lab file, starts containers on VLAN-tagged switch ports, and streams each node's status, hook events and packets to a CLI and a web UI. Anything O-RAN-specific beyond that (vendor nodes, YANG models, conformance logic) stays out of the core and comes in as packages or plugins.

### In scope for v1

- **Declarative labs.** Nodes, switches, links and VLANs live in one `lab.json`. Deploy and teardown are reproducible.
- **Node packages.** A `.rlpkg` zip holds a `node.json` manifest, a Dockerfile and the build context.
- **L2 fabric.** One software switch per lab, 802.1Q VLANs per port, and both access and trunk ports.
- **Traffic visibility.** Capture on every node port, with live counters, a packet list and pcapng export for Wireshark.
- **Node SDK (C++ and Python).** Stage reporting, metrics, logs, and inspectors that expose in-memory state.
- **API discovery.** Each node gets a catalog built from its manifest, its SDK registrations and protocol probes.

### Out of scope for the core

- **Hardware-accurate fronthaul timing.** veth has no hardware timestamping, so PTP runs in software mode only.
- **Conformance work.** No O-RAN conformance verdicts, no vendor YANG models, and nothing from any company project.
- **Kubernetes and multi-host labs.** These can come later as a driver behind the same interfaces.

---

## Architecture

```
            ┌──────────────┐                 ┌──────────────┐
            │    Web UI    │                 │  ranlab CLI  │
            └──────┬───────┘                 └──────┬───────┘
                   │      REST + WebSocket          │
┌──────────────────┴────────────────────────────────┴───────────────────┐
│ ranlab-api  (Python, FastAPI, unprivileged)                           │
│  ┌──────────────┐ ┌────────────────┐ ┌──────────────┐ ┌─────────────┐ │
│  │Lab reconciler│ │Package registry│ │  Agent hub   │ │ API catalog │ │
│  └──────────────┘ └────────────────┘ └──────▲───────┘ └─────────────┘ │
│  ┌──────────────────────────────┐           │                         │
│  │ Event bus + store (SQLite)   │           │                         │
│  └──────────────────────────────┘           │                         │
└─────────────────┬───────────────────────────┼─────────────────────────┘
                  │ Unix socket, JSON frames  │
┌─────────────────▼───────────────────────────┼─────────────────────────┐
│ ranlab-netd  (C++17, CAP_NET_ADMIN/NET_RAW) │                         │
│  ┌───────────────┐ ┌─────────────┐          │                         │
│  │Network manager│ │ Capture mgr │          │                         │
│  └───────────────┘ └─────────────┘          │                         │
└─────────┬───────────────────────────────────┼─────────────────────────┘
          │ creates veths, sets VLANs, taps ports
       ┌──▼────────────────────────────────────────────┐
       │  Lab switch: Linux bridge, vlan_filtering=1   │
       └──┬──────────┬──────────────┬─────────────┬────┘
          ● tap      ● tap          ● tap         ● tap   (host-side veth)
       ┌──┴───┐   ┌──┴───┐   ┌──────┴──────┐  ┌───┴────────┐
       │ O-RU │   │ O-DU │   │ PTP GM      │  │Orchestrator│
       │ SDK  │   │ SDK  │   │ linuxptp    │  │ SDK        │
       └──┬───┘   └──┬───┘   └──────┬──────┘  └───┬────────┘
          └ ─ ─ ─ ─ ─┴─ ─ ─ ─ ─ ─ ─ ┴ ─ ─ ─ ─ ─ ─ ┘ ─ ─ ▶ agent hub
            SDK Unix socket per node (out of band of the data plane)
```

The data plane (switch, veths, VLANs) and the telemetry path (SDK sockets) never share a link. A node whose networking is broken can still report its stages.

Only `ranlab-netd` holds capabilities, and it never parses untrusted input (package zips, user JSON, HTTP): `ranlab-api` validates everything first and sends netd small typed requests, which netd checks again. This is privilege separation, as in OpenSSH.

### Controller modules

| Module | Process | Responsibility |
| --- | --- | --- |
| Lab reconciler | api (Python) | Takes the desired state from `lab.json` and the actual state from Docker and netlink, then loops until they match. Idempotent and safe across restarts. |
| Package registry | api (Python) | Imports `.rlpkg`, validates it, builds the image and caches it by content digest. |
| Network manager | netd (C++) | Handles veth pairs, bridges, VLAN membership and `tc netem`. All switch work goes through a `SwitchDriver` interface (an abstract C++ class). |
| Capture manager | netd (C++) | Runs one AF_PACKET worker per port and keeps the counters and pcapng rings. |
| Agent hub | api (Python) | Owns one Unix socket per node and speaks the SDK protocol. |
| API catalog | api (Python) | Merges the manifest, SDK registrations and probe results into one catalog. |
| Event bus + store | api (Python) | SQLite for state, plus pub/sub to WebSocket clients. |

---

## Open-core boundary and licensing

- **License.** Apache-2.0 for the core and both SDKs. It's permissive, so proprietary node software can link the SDK, and it includes a patent grant.
- **Contributions.** Accepted under the DCO, meaning every commit carries a `Signed-off-by:` line. There is no CLA.
- **Downstream work.** Commercial or private projects consume released artifacts only: the REST API, SDK releases, node packages and plugin interfaces. They never fork the core.
- **Never commit** O-RAN Alliance spec text, vendor YANG models, proprietary code or real captured traffic. Ship only your own dummy nodes and synthetic pcaps. Check a YANG model's license before vendoring it.

| Extension point | Core interface |
| --- | --- |
| Node package | `node.json` + Dockerfile |
| Switch driver | `SwitchDriver` (abstract C++ class in netd) |
| Protocol decoder | `Decoder` plugin, or a tshark dissector |
| UI panel | Inspector `ui` hint, or a panel bundle |
| Auth | Reverse proxy in front of the API |

---

## Node package format

A node package is a zip with the `.rlpkg` extension. `ranlab pkg build ./dir` validates a directory and zips it.

```
dummy-oru-1.2.0.rlpkg
├── node.json          manifest (required)
├── Dockerfile         or "image" in node.json instead of "build"
├── context/           build context
├── apis/openapi.yaml  optional API specs
├── ui/                optional panel definitions
└── README.md
```

The package declares interface defaults. `lab.json` decides the real wiring.

```json
{
  "schemaVersion": "0.1",
  "name": "dummy-oru",
  "version": "1.2.0",
  "kind": "oru",
  "description": "Simulated O-RU for fronthaul and M-Plane tests",
  "build": {
    "dockerfile": "Dockerfile",
    "context": "context/",
    "args": { "BUILD_TYPE": "debug" },
    "platforms": ["linux/amd64", "linux/arm64"]
  },
  "runtime": {
    "command": ["/usr/bin/oru-sim", "--config", "/etc/oru.yaml"],
    "env": { "LOG_LEVEL": "info" },
    "capabilities": ["NET_RAW"],
    "resources": { "cpus": 1.0, "memoryMiB": 512 }
  },
  "interfaces": [
    { "name": "fh0", "role": "fronthaul", "mode": "trunk", "vlans": [100, 101], "mtu": 9000 },
    { "name": "mp0", "role": "m-plane", "mode": "access", "vlan": 200 }
  ],
  "sdk": { "language": "cpp", "required": true },
  "stages": ["boot", "netconf-up", "ptp-locked", "carrier-active"],
  "apis": [
    { "name": "m-plane", "protocol": "netconf", "port": 830 },
    { "name": "debug", "protocol": "http", "port": 8080, "spec": "apis/openapi.yaml" }
  ],
  "health": { "type": "stage", "stage": "carrier-active", "timeoutSec": 120 },
  "ui": { "icon": "radio" }
}
```

- **`kind`** is one of `oru`, `odu`, `ocu`, `smo`, `ptp`, `orchestrator`, `router` or `custom`. It only chooses the icon and the default panels, so adding a new node type never needs a core change.
- **`stages`** are declared up front. The UI can then show every expected step as pending before the node reports anything.
- **`image`** can replace `build` for prebuilt images.

### Import checks

Treat every package as untrusted input.

1. Reject any zip entry with an absolute path, a `..` component or a symlink (zip-slip). Cap the total uncompressed size and the file count.
2. Validate `node.json` against `schema/node.schema.json` for its `schemaVersion`. Unknown fields are errors.
3. Refuse `privileged`, and any capability outside the allowlist, unless the lab admin enables it.
4. Store each package by the sha256 of its zip, and cache built images by that digest. Signing (minisign or cosign) comes later.

---

## Lab file format

```json
{
  "schemaVersion": "0.1",
  "name": "fh-smoke",
  "switches": [{ "name": "sw0", "driver": "linux-bridge" }],
  "nodes": [
    { "name": "gm",  "package": "ptp-gm@1.0.0" },
    { "name": "du1", "package": "dummy-odu@0.3.0" },
    { "name": "ru1", "package": "dummy-oru@1.2.0" }
  ],
  "links": [
    { "node": "gm",  "iface": "ptp0", "switch": "sw0", "mode": "access", "vlan": 300 },
    { "node": "du1", "iface": "fh0",  "switch": "sw0", "mode": "trunk",  "vlans": [100, 101, 300] },
    { "node": "ru1", "iface": "fh0",  "switch": "sw0", "mode": "trunk",  "vlans": [100, 101, 300] },
    { "node": "du1", "iface": "mp0",  "switch": "sw0", "mode": "access", "vlan": 200 },
    { "node": "ru1", "iface": "mp0",  "switch": "sw0", "mode": "access", "vlan": 200 }
  ],
  "impairments": [
    { "node": "ru1", "iface": "fh0", "delayUs": 50, "jitterUs": 5, "lossPct": 0 }
  ]
}
```

A node uses either `package` (a `.rlpkg` imported with `ranlab pkg`) or `image` (a plain container image, optionally with `command`). Plain images keep simple labs, such as the Phase 1 ping test, independent of the package system.

```json
{ "name": "a", "image": "alpine:3.20", "command": ["sleep", "infinity"] }
```

Schema: `schema/lab.schema.json`, with shared types in `schema/common.schema.json`. Secrets such as NETCONF credentials for probing go in a separate `secrets` block or file. They never go in packages.

---

## Networking: VLANs and switching

A Docker network carries **management traffic only**. The controller builds the data plane itself with veth pairs into a VLAN-aware Linux bridge.

Docker networks don't work for the data plane, for these reasons:

- The bridge driver has no per-endpoint VLAN tags.
- macvlan with `parent=eth0.100` gives you VLANs, but it binds to a host NIC, hides container-to-container traffic from the host, and can't move a port while it's live.
- Neither gives you a clean capture point on each node port.

### Wiring one node port

1. **Create the container.** Attach it only to the lab's management network, `ranlab-mgmt-<lab>`, which is a Docker user-defined bridge with DNS by node name.
2. **Wrap the entrypoint.** Run the package command through `ranlab-init`, a tiny entrypoint that waits until every declared interface exists and then `exec`s the real command.
3. **Find the namespace.** Get the container PID and open `/proc/<pid>/ns/net`.
4. **Create the veth pair.** Move the peer into the namespace and rename it to the declared name (for example `fh0`). Set the MTU and bring both ends up. Linux interface names can be at most 15 characters, so name the host end with a hash (for example `rl3fa91c02`) and store the mapping.
5. **Attach to the bridge.** Attach the host end to the lab's bridge, which is created with `vlan_filtering 1`, and remove default VLAN 1 from the port. The bridge is named `rlbr-` plus an 8-character hash of the lab and switch name (for example `rlbr-7c1e04aa`), because `rlbr-<lab>` would exceed the 15-character limit for most lab names.
6. **Set VLAN membership.**
   - An access port gets `vid <N> pvid untagged`. The node sees untagged frames.
   - A trunk port gets each VLAN tagged. The node creates its own `fh0.100` subinterfaces.
7. **Apply impairments and start capture.** Apply `tc netem` on the host end if the lab has impairments, then start the port's capture worker.

Do every step through rtnetlink (hand-written in `ranlab-netd`, see ADR 0003), not by shelling out to `ip` or `bridge`. Steps 1-3 (Docker) run in `ranlab-api`; steps 4-7 are requests to `ranlab-netd`.

### Runtime operations (no node restart)

| Operation | Mechanism |
| --- | --- |
| Move an access port to another VLAN | Delete and re-add the bridge VLAN entry |
| Add or remove a VLAN on a trunk | Bridge VLAN add/del on the host end |
| Link down or up | Set the host veth down or up; the node sees carrier loss |
| Delay, jitter, loss, rate limit | `tc qdisc change … netem` on the host end |
| Mirror a port | `tc mirred` to a mirror veth (Linux bridge) or an OVS mirror |
| Route between VLANs | A `router` node package with IP forwarding and VLAN subinterfaces |

Routing never happens in the host network namespace. The Linux bridge driver comes first. An Open vSwitch driver (OpenFlow rules, native mirrors, per-port stats) comes later.

---

## Traffic capture

Capture runs on the **host-side veth** of every port, so it sees exactly what the node sent and received, including VLAN tags on trunk ports.

1. **Capture worker.** Each port gets an AF_PACKET socket with a TPACKET_V3 ring and an optional BPF filter. The kernel moves VLAN tags into packet metadata, so reinsert them from auxdata. netd's TPACKET_V3 reader does this itself (libpcap would do it automatically; ADR 0003 explains why netd doesn't use libpcap).
2. **Counters.** Every second, publish per-port bytes, packets and drops, broken down by VLAN and by EtherType (eCPRI `0xAEFE`, PTP `0x88F7`, IPv4, IPv6, ARP).
3. **Pcap rings.** Keep a size-capped, rotating pcapng ring per port on disk, available for download.
4. **Packet list on demand.** The UI subscribes to a port with a filter. The server samples and rate-limits summaries, because U-plane traffic can far outrun what a browser can render.
5. **Two-tier decode.**
   - Light in-house decoders produce summary lines: Ethernet, VLAN, the eCPRI common header and the PTP message type.
   - For deep decode, the controller runs `tshark -T ek` on demand over a selected window.

### Limits

- **NETCONF runs over SSH.** Capture shows sessions, timing and sizes, but not the RPCs. RPC content comes from SDK hooks or an optional NETCONF proxy node.
- **veth throughput is CPU-bound.** Measure it on your hardware before promising U-plane rates.

---

## Node SDK

The SDK is a small library linked into node software. It reports to the controller over a Unix socket mounted into the container at `/run/ranlab/agent.sock`.

### Design rules

- **Identity.** The socket path identifies the node, so the SDK needs no tokens inside the lab.
- **Wire format.** Length-prefixed JSON frames (4-byte big-endian length), defined and versioned in `proto/agent.md` with a JSON Schema, like `proto/netd.md`.
- **Never blocks the caller.** Messages go into a bounded queue drained by a background thread. When it's full, drop the oldest message and report the drop count. Real-time threads must be able to call the SDK safely.
- **No-op without a controller.** If the socket is missing, every call returns immediately, so the same binary can ship to production.
- **Pull and push.** Inspectors are pulled: the controller invokes one, the SDK runs the callback on its own thread and returns JSON. `Watched` values are pushed when they change, with a rate limit.
- **No raw memory access.** The SDK never reads arbitrary process memory. Developers expose state by registering an inspector that serializes it, and they're responsible for that callback's thread safety.

### Messages

| Message | Direction | Carries |
| --- | --- | --- |
| Hello | node → controller | SDK version, language, PID |
| Stage | node → controller | name, status (`pending`, `running`, `ok`, `failed`), detail JSON |
| Metric | node → controller | name, value, labels |
| Log / Event | node → controller | level or type, message, fields |
| Register | node → controller | inspectors and actions, each with a JSON Schema and a `ui` hint |
| Invoke | controller → node | inspector or action name, arguments |
| Result | node → controller | JSON result or error |
| Heartbeat | both | liveness, queue drops |

### Python

```python
import ranlab

node = ranlab.connect()  # no-op handle when not running under ranlab

node.stage("boot", "ok")
with node.stage_span("netconf-up"):  # running, then ok, or failed on exception
    start_netconf_server()

node.metric("ptp_offset_ns", 42, labels={"port": "fh0"})

@node.inspector("cplane_sections", ui="table")
def cplane_sections():
    return [{"section": s.id, "prb_start": s.start, "num_prb": s.n}
            for s in sched.sections]

@node.action("reset_carrier")
def reset_carrier(args):
    carrier.reset(args.get("cc", 0))
    return {"ok": True}
```

### C++

```cpp
#include <ranlab/node.hpp>

int main() {
  auto node = ranlab::connect();  // no-op handle when absent
  node.stage("boot", ranlab::Status::Ok);

  node.inspector("prb_map", ranlab::Ui::Table, [&] {
    auto rows = ranlab::Json::array();
    for (auto& s : sched.sections())
      rows.push_back({{"section", s.id}, {"prb_start", s.start}, {"num_prb", s.n}});
    return rows;
  });

  ranlab::Watched<uint32_t> ru_state{node, "ru_state", 0};  // pushed on change
  ru_state = RU_STATE_READY;
}
```

Inspectors and actions are how developers build their own live-inspection APIs. Each one appears automatically in the API catalog and as a UI panel chosen by its `ui` hint: `table`, `kv`, `timeseries`, `json` or `log`.

### Implementation

- **C++.** A C++17 core with a C ABI (`ranlab.h`), so Rust, Go and C can bind to it later. Built with CMake.
- **Python.** Pure Python, implementing the same protocol, with no compiled dependency.
- **Conformance.** Both SDKs pass one conformance suite that replays a recorded controller session.

---

## API discovery

The **controller** builds each node's API catalog. The frontend only reads and searches it.

| Source | When | Yields |
| --- | --- | --- |
| Manifest `apis[]` | On deploy | Declared endpoints, protocol, port, spec file |
| SDK registrations | When the SDK connects | Inspectors and actions with schemas and `ui` hints |
| HTTP probe | After the declared port opens | OpenAPI from the `spec` file, else from `/openapi.json` |
| gRPC probe | After the declared port opens | Services and methods via server reflection |
| NETCONF probe | After SSH is up | `<hello>` capabilities and the YANG module list from `ietf-netconf-monitoring` (`get-schema`) |

Only declared ports are probed. Never port-scan.

```json
{
  "node": "ru1",
  "source": "sdk",
  "kind": "inspector",
  "name": "cplane_sections",
  "protocol": "ranlab",
  "inputSchema": null,
  "outputSchema": { "type": "array" },
  "ui": "table",
  "description": "C-Plane sections in the current slot"
}
```

"Try it" in the UI calls `POST /api/v1/labs/{lab}/nodes/{node}/invoke`. The controller proxies the call and logs it as an event on the node's timeline.

---

## Control-plane API and events

| Method and path | Purpose |
| --- | --- |
| `POST /api/v1/packages` | Upload a `.rlpkg` |
| `GET /api/v1/packages` | List packages and versions |
| `POST /api/v1/labs` | Create a lab from `lab.json` |
| `POST /api/v1/labs/{lab}/deploy` | Deploy a lab |
| `POST /api/v1/labs/{lab}/destroy` | Tear down a lab |
| `GET /api/v1/labs/{lab}/topology` | Nodes, ports, links, VLANs, status |
| `PATCH /api/v1/labs/{lab}/links/{link}` | Change VLANs, link state, impairments |
| `GET /api/v1/labs/{lab}/nodes/{node}/apis` | The node's API catalog |
| `POST /api/v1/labs/{lab}/nodes/{node}/invoke` | Call an inspector or action |
| `GET /api/v1/labs/{lab}/ports` | Per-port traffic counters and rates (live: `port.stats`) |
| `GET /api/v1/labs/{lab}/nodes/{node}/ports/{iface}/pcap` | Download the port's capture ring (pcapng) |
| `GET /api/v1/labs/{lab}/nodes/{node}/ports/{iface}/packets` | The newest frames, one decoded summary each |
| `GET /api/v1/labs/{lab}/nodes/{node}/ports/{iface}/decode` | tshark decode, field by field (`index`, `last`, `filter`) |
| `GET /api/v1/events` | Stored events (`after`, `lab`, `node`, `topic`, `limit`, `newest`) |
| `GET /api/v1/ws` | Event stream (same filters; resume with `after`) |
| `GET /api/v1/labs/{lab}/streams` | Stream routes and their counters |
| `GET /api/v1/streams?lab=&route=` | One stream route as Server-Sent Events |

The API is described by an OpenAPI 3 spec in `api/openapi.yaml`. It is the source of truth for the generated TypeScript client.

### Event envelope

```json
{
  "seq": 18342,
  "ts": "2026-12-14T10:02:11.123Z",
  "topic": "node.stage",
  "lab": "fh-smoke",
  "node": "ru1",
  "data": { "stage": "ptp-locked", "status": "ok", "detail": { "offset_ns": 42 } }
}
```

**Topics:** `lab.status`, `node.status`, `node.stage`, `node.metric`, `node.log`, `node.event` (a node's own named events, e.g. the demo grandmaster's `ptp.announce`), `port.stats`, `port.packets`, `api.catalog`, `link.changed` (a link edited at runtime).

Clients subscribe by topic, lab and node. After a reconnect, a client resumes from the last `seq` it received.

---

## Frontend

The frontend uses React, TypeScript and Vite. React Flow draws the topology canvas, and the API client is generated from the OpenAPI spec. The frontend holds no logic of its own; it only shows API state.

| View | What it shows |
| --- | --- |
| Topology | Nodes coloured by status. Links labelled with VLANs and live packet rates. Drag a port to another VLAN, or take a link down. |
| Node | Stage timeline, metrics, logs, inspector panels, and the API catalog with "try it". |
| Traffic | Per-port counters, a filtered packet list, and pcap download. |
| Packages | Upload, validation errors, build logs and versions. |

---

## Repo layout and tech stack

```
ranlab/
├── controller/          Python: ranlab-api (FastAPI) and the ranlab CLI
│   └── src/ranlab_controller/
│       ├── lab/         lab loading, validation, reconciler
│       ├── pkg/         .rlpkg import, validation, image build
│       ├── agenthub/    per-node Unix sockets, SDK protocol
│       ├── catalog/     API discovery and probes
│       ├── netd/        client for ranlab-netd
│       └── api/         REST, WebSocket, event bus, store (SQLite)
├── netd/                C++17: ranlab-netd (privileged)
│   ├── src/netfab/      veth, bridge, VLAN, netns, tc; SwitchDriver
│   └── src/capture/     AF_PACKET workers, counters, pcapng rings
├── init/                C: ranlab-init, in-container entrypoint wrapper (static binary)
├── api/openapi.yaml     REST API spec (exported from FastAPI, checked in CI)
├── proto/netd.md        api <-> netd protocol (+ netd.schema.json)
├── proto/agent.md       SDK wire protocol (+ agent.schema.json)
├── schema/              node.schema.json, lab.schema.json, common.schema.json
├── sdk/cpp/             headers, C ABI, CMake
├── sdk/python/          pure-Python package
├── web/                 React frontend
├── examples/nodes/      dummy-oru, dummy-odu, ptp-gm (linuxptp), router
├── examples/labs/       fh-smoke.json and others
├── tests/e2e/           labs deployed and asserted in CI
├── scripts/preflight.sh host capability check
├── docker/              api and netd image definitions
├── compose.yaml         api (with the UI) + netd; compose.dry.yaml: no-root stand-in
└── docs/                plan, design notes, ADRs
```

| Layer | Choice |
| --- | --- |
| API service and CLI | Python 3.12+, FastAPI, Pydantic, jsonschema |
| Privileged network daemon | C++17, CMake, GoogleTest |
| Entrypoint wrapper | C, statically linked |
| Containers | Docker Engine API via docker-py (Podman later, behind the same interface) |
| Netlink | rtnetlink over a raw `AF_NETLINK` socket, kernel UAPI headers only (ADR 0003) |
| Capture | AF_PACKET TPACKET_V3 rings; pcapng written directly (ADR 0003) |
| Deep decode | tshark (optional) |
| Store | SQLite |
| API | REST + WebSocket, OpenAPI 3 |
| api <-> netd | Length-prefixed JSON over a Unix socket (`proto/netd.md`) |
| SDK wire | Length-prefixed JSON over a Unix socket (`proto/agent.md`) |
| SDK C++ | C++17, CMake, C ABI core |
| SDK Python | Pure Python |
| Frontend | React, TypeScript, Vite, React Flow |
| CI | GitHub Actions, plus a privileged runner for e2e |
| Release | Multi-arch images (amd64, arm64) on GHCR from a version tag; `docker compose` |

---

## Run it with Docker Compose

Two containers: **ranlab-api** (the API, the web UI, tshark, ranlab-init) and **ranlab-netd** (the fabric daemon).

```sh
docker compose up -d        # released images from GHCR; `--build` builds them from this checkout
# open http://127.0.0.1:8080
```

- **netd** runs in the host's network and PID namespaces, as uid 10001. Its binary carries exactly four file capabilities (`NET_ADMIN`, `SYS_ADMIN`, `SYS_PTRACE`, `NET_RAW`), and `cap_add` puts them in the container's bounding set. Without them the kernel refuses to start it.
- **The API** holds the Docker socket and has no authentication, so it listens on `127.0.0.1` only.
- **State** (database, packages, agent sockets) lives in `RANLAB_STATE_DIR` (default `/var/lib/ranlab`). It is mounted at the same path inside the API container, because Docker resolves the bind mounts the API asks for on the host.
- **Without root:** `docker compose -f compose.yaml -f compose.dry.yaml up -d --build` replaces netd with a stand-in that accepts every fabric request and reports synthetic traffic. The UI works; nodes get no lab interfaces.

## A real 5G network: OCUDU, Open5GS and srsUE

`examples/labs/ocudu-zmq.json` runs a 5G standalone network with no radio hardware: the [OCUDU](https://docs.ocudu.org/) gNB, the [Open5GS](https://open5gs.org/) core and srsUE, with a ZeroMQ virtual radio between gNB and UE. N2 (NGAP over SCTP), N3 (GTP-U) and the radio each get their own VLAN, so the Traffic view shows real NGAP and GTP-U.

```sh
make ran-images     # once: builds the three programs from pinned upstream source (~20 min)
make ran-smoke      # without root: the UE attaches and pings the core through GTP-U (~15 s)
```

Then upload `examples/nodes/{open5gs-core,ocudu-gnb,srsue}` (built with `ranlab pkg build`) and deploy the lab. **It needs the real fabric** (`docker compose up`, not the dry stand-in): the nodes put their addresses on lab interfaces. Details, the licences and the known quirks: [examples/images/](examples/images/README.md) and [Phase 31](docs/phases/31-ocudu.md).

---

## Development environment (Asahi Linux, arm64)

The primary dev machine runs **Asahi Linux on Apple Silicon (aarch64)**. That has some consequences for the build:

- **Multi-arch images.** Every example node image must build for `linux/arm64`, and `linux/amd64` too where possible. Use `docker buildx`.
- **Custom kernel.** Asahi kernels are custom builds. Some modules the lab needs may be missing or not loaded. Run the preflight check before Phase 1.
- **Docker Engine.** Fedora-based Asahi may default to Podman. The controller targets the Docker Engine API, so make sure a real `dockerd` is running.
- **No x86 vendor images.** x86-only vendor images run only under QEMU emulation, which is slow. Prefer native arm64 builds.

### Preflight checks (`scripts/preflight.sh`)

The script must check these, and print a clear PASS or FAIL for each:

1. **Architecture.** Report the host architecture (`uname -m`).
2. **Docker.** Docker Engine is reachable, and `docker info` reports the server version and architecture.
3. **Kernel modules.** These must be present or loadable: `bridge`, `veth`, `8021q`, `sch_netem`, `af_packet`.
4. **VLAN filtering.** Create a throwaway bridge with `vlan_filtering 1`, add a veth to it with a VLAN, then delete both.
5. **netem.** Apply a `netem` qdisc to a throwaway veth, then remove it.
6. **AF_PACKET.** An AF_PACKET socket can be opened, which needs root or `CAP_NET_RAW`.
7. **Namespaces.** A network namespace can be created and deleted.
8. **Tools.** Report whether `tshark` and `docker buildx` are present. These are optional and give a WARN, not a FAIL.

The script cleans up everything it creates, even on failure (`trap`).

---

## Roadmap

Each phase ends at a gate you can verify. Downstream projects can start building on the core after Phase 3.

| Phase | Deliverables | Gate (exit criteria) |
| --- | --- | --- |
| **0 · Foundations** | Repo, Apache-2.0, DCO, `node.schema.json`, `lab.schema.json`, `proto/agent.md`, `scripts/preflight.sh` | Schemas and wire spec reviewed and tagged `v0`; preflight passes on the dev machine |
| **1 · Fabric** | `ranlab-api` + `ranlab-netd` deploy `lab.json`: containers, `ranlab-init`, veth plumbing, Linux bridge VLANs, access and trunk ports. CLI `ranlab up` / `ranlab down` | Two nodes ping each other on VLAN 100 and can't reach a node on VLAN 200; `ranlab down` leaves no stray interfaces |
| **2 · Packages** | `.rlpkg` import, zip safety checks, schema validation, image build and digest cache; `ranlab pkg build` | Dummy O-RU deploys straight from its zip |
| **3 · Observability** | Per-port capture, counters, rotating pcapng; Python and C++ SDK (stages, metrics, inspectors, actions) over the Unix socket; event WebSocket | Stage timeline and live packets-per-second stream over the WebSocket |
| **4 · Frontend** | Topology canvas, node view, traffic view, packages view, API catalog (manifest, SDK, OpenAPI, NETCONF) | A PTP GM + O-DU + O-RU demo lab runs end to end in the UI |
| **5 · Runtime control** | Live VLAN moves, link down/up, `tc netem` impairments, OVS driver, port mirroring, e2e suite | E2E suite green in CI on a privileged runner |

A good first real workload for Phases 2–4 is the official O-RAN SC simulated O-RU and O-DU (SIM project), packaged as `.rlpkg`.

---

## Risks and open decisions

| Risk | Impact | Mitigation |
| --- | --- | --- |
| IP ownership | An employer could claim the core | Build on your own time and hardware, or get written approval; Apache-2.0; separate repos |
| Shared kernel clock | A PTP client in a container that disciplines the clock changes the host clock for every node | Run ptp4l clients measure-only (`free_running 1`) and report the offset via the SDK |
| No hardware timestamps on veth | PTP accuracy is software-level only | Label results as functional, not timing-accurate |
| U-plane volume | Capture and UI overload | Counters every second, sampled packet lists, size-capped pcap rings |
| Encrypted M-Plane | RPCs not visible in capture | SDK hooks; optional NETCONF proxy node |
| Untrusted packages | Privilege escalation on the host | No privileged mode, capability allowlist, zip checks |
| 15-character interface names | Name collisions | Hashed host-side names, mapping in the store |
| arm64 dev machine | x86-only images won't run natively | Multi-arch builds; QEMU as a slow fallback |

### Open decisions

- [ ] Project name and package extension
- [x] Controller language: **C++ privileged core (`ranlab-netd`) + Python API (`ranlab-api`)** ([ADR 0002](docs/adr/0002-cpp-python-split.md), superseding [ADR 0001](docs/adr/0001-go-controller.md))
- [ ] `lab.json` only, or YAML accepted as well
- [ ] Linux bridge only in v1, or OVS from the start
- [ ] Whether M-Plane defaults to its own VLAN on the switch or to the management network

---

## Notes for coding agents

Read this section before changing code.

### Order of work

1. Follow the roadmap. Don't start a phase until the previous gate passes.
2. Start with `scripts/preflight.sh` and run it on the host. If a check fails, stop and report which one, rather than working around it.
3. Phase 0 artifacts (schemas, proto, OpenAPI) are contracts. Change them deliberately, bump `schemaVersion`, and update the examples in the same commit.

### Host safety

- The controller and the e2e tests change host networking and need root or `CAP_NET_ADMIN`.
- Prefix every interface, bridge, namespace and Docker network you create with `rl`, `rlbr-` or `ranlab-`.
- Clean up only objects that carry those prefixes. Never touch other host interfaces, routes, firewall rules or Docker networks.
- Tests must clean up after themselves, even when they fail.
- Never change the host clock, host routing tables or `sysctl` settings outside a lab namespace.

### Code conventions

- **Python (controller).** Typed, formatted and linted with `ruff` (`ruff.toml`). Errors carry context (`raise ... from e`).
- **C++ (netd).** C++17, CMake, `clang-format`, warnings as errors. Every request from the API is validated again in netd. No shelling out to `ip`, `bridge` or `tc` in production code; use rtnetlink. (Tests may use the CLI tools to verify state.)
- **Unit tests** cover pure logic: schema validation, zip checks, the reconciler diff and name hashing.
- **Integration tests** for `netfab` run in a throwaway network namespace and run inside a user namespace (`unshare --user --map-root-user --net`), so they need no root.
- **C++ SDK.** C++17 and CMake. It must build on aarch64 and x86_64. The C ABI is stable once tagged.
- **Python SDK.** Pure Python, standard library only, and typed.
- **Commits** are small, one concern each, and carry `Signed-off-by:`.

### Phase 1 acceptance test (target for the first milestone)

```
ranlab up examples/labs/two-node-vlan.json
# nodes a, b on VLAN 100 (access); node c on VLAN 200 (access)
# expect: a <-> b ping succeeds, a -> c ping fails
ranlab down two-node-vlan
# expect: no rl*/rlbr-* interfaces, no ranlab-* Docker networks remain
```

---

## Prior art

- **[containerlab](https://containerlab.dev/)**: container network labs and veth wiring. Read its source for the netlink plumbing patterns.
- **[netlab](https://netlab.tools/)**: declarative VLAN and trunk definitions on top of containerlab.
- **[O-RAN SC simulators](https://docs.o-ran-sc.org/)**: simulated O-RU (OpenFronthaul M-Plane) and O-DU (O1) as Docker images. These are good first packages.
- **[OpenRAN Gym](https://openrangym.com/) / Colosseum** and **ns-O-RAN**: research testbeds and simulation for RIC and AI work.
- **OpenAirInterface**, **srsRAN**: open RAN stacks that can run as workloads inside a lab.

## License

Apache-2.0 (to be added as `LICENSE` in Phase 0).

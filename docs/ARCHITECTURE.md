# ranlab architecture, as built

The README describes what ranlab is meant to be. This document describes what
the code does today, and where. Each section names the files to read and the
phase guide (`docs/phases/NN-*.md`) that explains the reasoning.

## Processes

```mermaid
flowchart TB
  ui["Web UI<br/>React, served by the API"] -- "REST + WebSocket" --> api
  cli["ranlab CLI"] -- "REST, or in-process" --> api
  subgraph apiBox["ranlab-api (Python, FastAPI)"]
    api["routes"] --> svc["LabService"]
    svc --> rec["reconcile.up / down"]
    svc --> bus["EventBus + SQLite log"]
    hub["Agent hub<br/>one Unix socket per node"] --> bus
    poll["PortStatsPoller (1 s)"] --> bus
  end
  rec -- "Docker API" --> docker[("Docker daemon")]
  rec -- "length-prefixed JSON<br/>Unix socket" --> netd
  poll --> netd
  subgraph netdBox["ranlab-netd (C++17, 4 capabilities)"]
    netd["handlers"] --> nl["rtnetlink: veth, bridge,<br/>VLAN, netem"]
    netd --> cap["AF_PACKET workers:<br/>counters, pcapng rings"]
  end
  docker --> nodes["node containers<br/>(ranlab-init as PID 1)"]
  nl --> br["Linux bridge rlbr-*<br/>vlan_filtering=1"]
  br --- nodes
  nodes -. "SDK socket<br/>(out of band)" .-> hub
```

| Process | Privilege | Holds | Code |
|---|---|---|---|
| ranlab-api | unprivileged, but holds the Docker socket (root-equivalent) | labs, events, packages, agent sockets | `controller/src/ranlab_controller/` |
| ranlab-netd | `NET_ADMIN`, `SYS_ADMIN`, `SYS_PTRACE`, `NET_RAW` only | nothing persistent; the kernel is its state | `netd/src/` |
| ranlab-init | PID 1 in each node; none | the node's command | `init/ranlab-init.c` |
| nodes | what their package asks for (`RANLAB_ALLOW_CAPS`) | their own app; the SDK | `sdk/python`, `sdk/cpp` |

The **data plane** (bridge, veths, VLANs) and the **telemetry path** (SDK
sockets) never share a link. A node whose network you just broke can still
report that it broke.

## Flows

### Deploy (`POST /labs/{lab}/deploy`)
`api/service.py: deploy` → `reconcile.py: up`. Every step is *ensure*, never
*create*: it reads the current state, changes only what differs, and reports
what it changed. Running it twice is safe, and the second run reports nothing.
After a crash, "deploy again" is the recovery.

```mermaid
sequenceDiagram
  participant S as LabService
  participant R as reconcile.up
  participant D as Docker
  participant N as netd
  participant H as Agent hub
  S->>R: lab (status: deploying)
  R->>N: hello (protocol, capabilities)
  R->>D: ensure network ranlab-<lab>
  R->>H: set stream routes
  loop each node
    R->>H: open_node → agent dir (socket)
    R->>D: ensure_node(spec) → PID
  end
  loop each switch
    R->>N: ensure_switch → rlbr-<hash>
  end
  loop each link
    R->>N: ensure_port(pid, VLANs, MTU, state)
    R->>N: ensure_impairment (none removes)
    R->>N: capture_start
  end
  R-->>S: UpReport(changed, containers)
  S->>S: status deployed, event lab.status
```

- **netd moves a veth end into a node** by opening `/proc/<pid>/ns/net` and
  calling `setns`. That is why netd needs `SYS_ADMIN` and `SYS_PTRACE`, and why
  it refuses a PID in its own namespace (`netfab/netns.cpp`, `server/handlers.cpp`; Phases 8 and 12).
- **Names are hashes.** Interface names are 15 bytes at most, so a port is
  `rl` + an 8-hex-digit FNV-1a hash of lab, node and interface, and a bridge is
  `rlbr-` + a hash of lab and switch. The readable alias
  (`ranlab:<lab>/<node>/<iface>`) is stored on the link, and `list`/`teardown`
  find a lab's links by alias, never by guessing names (`netfab/names.cpp`).
- **Destroy** (`reconcile.down`) removes the containers, then `teardown` (every
  link whose alias starts with the lab), then the agent sockets.

### Changing a link at runtime (`PATCH /labs/{lab}/links/{link}`)
`service.patch_link`:
1. Apply the patch to the stored lab's JSON, then run the whole document
   through `lab.parse()`. That is the same schema and semantic checks as a new
   lab file.
2. If the lab is deployed, call `ensure_port` and `ensure_impairment` for that
   one port.
3. Store the change, and publish `link.changed`.

The node is never restarted. The veth stays (same ifindex): only the bridge
VLAN table, `IFF_UP`, or the root qdisc changes (Phase 28).

### Capture and decode
Each port has an **AF_PACKET TPACKET_V3** worker in netd. It counts everything
(by direction, VLAN and ethertype) and writes a pcapng ring
(`netd/src/capture/`).
- `PortStatsPoller` asks for `capture_stats` once a second, and publishes rates
  as `port.stats`.
- For frames, netd sends the ring's file descriptors over the socket
  (**`SCM_RIGHTS`**), and the API reads them. No file path is shared, so the
  API can read rings it couldn't open by name.
- Deep decode runs **tshark** (`capture/tshark.py`):
  - no shell; the filter is one argument;
  - an empty config directory; a timeout; capped output;
  - at most 2 at once, else 429;
  - run as `nobody` when the API is root (Phases 22, 23, 27, 29).

### Nodes talking: SDK, events, stream routes
- **Hello.** A node's SDK connects to `/run/ranlab/agent.sock` (its own
  directory, bind-mounted) and sends `hello`. The hub knows which node it is
  from the socket, not from anything the node claims.
- **Upward.** Stages, metrics, logs, events, APIs and inspectors go up as
  messages. Each becomes an event on the bus (`node.stage`, `node.metric`, …).
- **Invoke.** `POST /invoke` sends a request down the same socket and waits
  for the reply (Phases 19–21).
- **Stream routes** (lab file `streams`) forward chosen topics from some nodes
  to another node's socket. Each route has a token bucket, so a chatty
  producer can't flood a consumer (`agenthub/routes.py`, `docs/design/streams.md`).

### Events to the browser
Every event gets a sequence number and is stored in SQLite (`store/sqlite.py`),
then fanned out to subscribers. The WebSocket (`api/stream.py`) does this:
1. Subscribe **first**.
2. Replay from the log after the client's `after`. It sends `gap` if older
   events were pruned.
3. Send `live`.
4. Forward live events, skipping any `seq` already sent in the replay.

A slow client is closed with "reconnect with after=N" rather than buffering
without limit. The UI hooks (`web/src/hooks/useEvents.ts`) read `last_seq`
before the REST load and stream from there. Nothing falls between the snapshot
and the stream (Phases 16, 24, 26).

## Trust boundaries

| Boundary | What protects it |
|---|---|
| HTTP clients → API | **None (no auth).** It binds 127.0.0.1 by default and warns otherwise; compose publishes on 127.0.0.1 only. |
| API → netd | Only typed, small requests. netd re-validates every field (names, VLANs, ranges) and checks the client's uid with `SO_PEERCRED` (root, its own uid, or `--allow-uid`). |
| netd → host | It only creates or touches `rl*`/`rlbr-*` names it can map back to a `ranlab:` alias. It never touches other interfaces, routes or sysctls (`netfab/names.cpp`, the handler tests). |
| Packages → API | Every zip entry checked before anything is extracted (zip slip, symlinks, duplicate names, zip bombs by counting real bytes); manifest schema; capability allow-list (`RANLAB_ALLOW_CAPS`) (`packages/archive.py`, `manifest.py`). |
| Captured frames → tshark | Sandboxed process: no shell, bounded, no config, `nobody` as root (above). |
| Node → API | Its own socket directory only; the hub identifies it by socket. Frames are at most 1 MiB, at most 16 calls can be in flight per node, and routes are rate-limited (`agenthub/`). |

## State, and what survives a restart

| What | Where | On restart |
|---|---|---|
| Labs, status | SQLite (`RANLAB_DB`) | A lab caught *deploying*/*destroying* is marked **failed** (`service.recover`); deploy or destroy again. |
| Events | SQLite, pruned oldest-first | Clients resume by `seq` (or get `gap`). |
| Packages | `packages/` beside the DB, plus Docker images by digest | Kept. |
| Fabric | the kernel | Kept; the next deploy reconciles. netd itself holds nothing. |
| Agent sockets | `RANLAB_AGENT_DIR` | Recreated; SDKs reconnect (the mount is the directory, so a new socket inode is seen). |
| Stream-route acks | memory | Routes start from new events. |

## Where it is tested

| Level | What | Runs |
|---|---|---|
| Unit | C++ handlers, netlink, pcapng; Python models, service, routes, SDK; the UI's pure functions and views | `make netd-test test sdk-cpp-test web-test` |
| Kernel, no root | netd's own code in `unshare -rn`: veth, VLAN isolation by ping, netem by RTT, capture, runtime changes | `netd_integration_tests` (in `make netd-test`) |
| System, no root | Real netd and reconciler with namespace "containers": the whole fabric, drift repair, `PATCH` round trip | `controller/tests/netd_scenario.py` |
| Real containers | Docker-backed runtime, packages, the demo lab | `test_*_docker.py` (in `make test`) |
| UI against the real API | Labs, topology, node view, demo, link editor | `make web-gate` (dry fabric) |
| Shipped images | netd on musl, its capabilities; compose with UI, deploy, fd passing, tshark | `make images-test compose-gate` |
| Root, end to end | The README Phase 1 lab with real Docker and real netd | `make e2e` (CI) |

`docs/phases/` explains, phase by phase, what was built and why, what broke and
how it was found, and which sabotages each test catches.

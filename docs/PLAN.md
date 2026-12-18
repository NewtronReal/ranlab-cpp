# ranlab build plan: 30 phases

The README is the spec. This file is the order of work. Each phase is small (30–60 min),
ends with a **gate** you can check, and teaches a named set of **concepts**. Do not start a
phase until the previous gate passes (except at the marked fork points).

**Stack** ([ADR 0002](adr/0002-cpp-python-split.md)): `ranlab-api` and the CLI in Python
(FastAPI), the privileged `ranlab-netd` in C++17, `ranlab-init` in C, SDKs in C++ and Python,
frontend in React/TypeScript. Phases 1–4 were first built in Go; that prototype is kept in
[NewtronReal/ranlab](https://github.com/NewtronReal/ranlab) at tag `go-prototype`.

## Honest scope

30 phases is roughly 30–40 focused hours. In two days, *with real understanding*, the
realistic finish line is the **Phase 1 gate (P13)**: two containers ping on VLAN 100,
cannot reach VLAN 200, and `ranlab down` leaves nothing behind. That alone is a strong
GitHub demo. P14–P30 continue after that.

Backlog (not in the 30): OVS driver, NETCONF/gRPC probes, package signing.
Added on request: tshark deep decode (P23b), node-to-node stream routes (P21b, see
`docs/design/streams.md`), C++ SDK (P21c).

## Git workflow

- `main` is always green. One branch per phase: `phase/NN-short-name`.
- Commits are small and signed off: `git commit -s -m "netfab: add veth helper"`.
- From P5 on, merge through a PR once CI is green.
- Tag at each README gate: `v0.0.1-p0` (foundations), `v0.1.0` (fabric), and so on.
- **Fork points** (work in parallel branches, merge later) are marked ⑂.

## Phases

### Track A · Foundations (README Phase 0)

| # | Phase | Concepts you learn | Gate |
|---|---|---|---|
| 1 ✅ | Repo skeleton: git, LICENSE (Apache-2.0), DCO, Makefile, `.gitignore` | Open-source licensing, DCO vs CLA, Make targets | `make all` runs |
| 2 ✅ | `scripts/preflight.sh` | Kernel modules, namespaces, `vlan_filtering`, netem, `trap`, user namespaces | All checks PASS without root; nothing `rl*` left behind |
| 3 ✅ | `schema/*.schema.json`, example labs, fixtures, `scripts/validate-schemas.py` | JSON Schema, contracts-first design | 27 files validate as expected |
| 4 ✅ | Python lab loader + `ranlab validate` (`controller/`) | Pydantic models, jsonschema registries, semantic checks, pytest parametrize | 39 tests green; same verdicts as the Go prototype |
| 4b ✅ | C++ skeleton: `netd/` with CMake, `ranlab-netd --version`, GoogleTest, `clang-format` | CMake targets, out-of-source builds, warnings as errors, `ctest` | `make all` builds and tests C++ too |
| 5 ✅ | CI: GitHub Actions running ruff, pytest, schema check, CMake build + ctest (GCC and Clang) | CI pipelines, matrices, caching, branch protection | Green check on a PR |

### Track B · Fabric (README Phase 1)

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 6 ✅ | **Learning phase:** build the lab by hand with `ip netns`, `ip link`, `bridge vlan`, watch tags with `tcpdump -e`. Write it up in `docs/fabric-by-hand.md` | veth pairs, bridges, 802.1Q access vs trunk, PVID, untagged | Two netns ping on VLAN 100, not 200, all by hand |
| 7 ✅ | netd: rtnetlink (hand-written, ADR 0003); hashed names (`rl3fa91c02`, `rlbr-<hash>`); bridge create/delete | Netlink messages and attributes, IFNAMSIZ, RAII for sockets, idempotency | GoogleTest unit tests; integration test in a user namespace |
| 8 ✅ | netd: veth pair → move into a netns → rename → MTU → up | `setns(2)` per thread, `/proc/<pid>/ns/net`, file descriptors | Integration test creates and verifies `fh0` inside a netns |
| 9 ✅ | netd: VLAN access/trunk membership; `SwitchDriver` abstract class | Bridge VLAN netlink API (`AF_BRIDGE`, `IFLA_BRIDGE_VLAN_INFO`), virtual interfaces in C++ | Integration test reproduces the P6 ping result |
| 10 ✅ | api: Docker via docker-py: mgmt network, create/start/remove containers, get PID | Docker Engine API, labels for ownership | Container starts on `ranlab-mgmt-<lab>`, PID printed |
| 11 ✅ | `init/ranlab-init` in C: static binary that waits for interfaces then `exec`s | Static linking, `execve`, PID 1 duties (signals, zombies) | Container waits until `fh0` appears, then runs its command |
| 12 ✅ | `proto/netd.md`; netd Unix-socket server; Python netd client; reconciler; `ranlab up` / `ranlab down` | Privilege separation, length-prefixed JSON framing, declarative reconcile loops | `up` twice is a no-op; `down` removes everything |
| 13 🔶 | `tests/e2e/two-node-vlan.sh` + run it in CI (written; root steps run in CI; tag after the job is green) | E2E testing, privileged CI, cleanup on failure | **README Phase 1 gate.** Tag `v0.1.0` |

### Track C · API service

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 14 ✅ | FastAPI `ranlab-api`: `/api/v1/labs` endpoints; export `api/openapi.yaml`; CLI becomes an API client | API design, OpenAPI 3 generated from code, REST status codes | `curl` creates and deploys a lab |
| 15 ✅ | SQLite store + event bus with `seq` numbers | Embedded DBs, migrations, pub/sub with asyncio | Events persist across a restart |
| 16 ✅ | `GET /api/v1/ws` event stream with resume-from-seq | WebSockets, backpressure, at-least-once delivery | `websocat` shows events; reconnect resumes |

⑂ **Fork after P14:** the frontend (P24) only needs the OpenAPI spec, so it can start on its
own branch against a mock server while P15–P23 continue.

### Track D · Packages (README Phase 2)

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 17 ✅ | `.rlpkg` import: zip-slip, symlink, size and count caps | Untrusted input handling, path traversal attacks | Unit tests with crafted malicious zips all rejected |
| 18 ✅ | Manifest validation, capability allowlist, sha256 store, image build cache, `ranlab pkg build`, `examples/nodes/dummy-oru` | Content addressing, Docker build API, least privilege | **README Phase 2 gate:** dummy O-RU deploys from its zip |

⑂ P17–18 and P19–23 don't depend on each other; they can be parallel branches.

### Track E · Observability (README Phase 3)

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 19 ✅ | `proto/agent.md` (with `Subscribe`/`Deliver` for P21b) + agent hub (asyncio, one Unix socket per node, length-prefixed frames) | JSON framing (shared with netd), socket-path identity | Test client sends Hello, hub logs it |
| 20 ✅ | Python SDK: `connect()` no-op, `stage`, `stage_span`, `metric`, bounded queue thread | Non-blocking design, drop-oldest queues, context managers | Stages from a dummy node show up as events |
| 21 ✅ | Python SDK: inspectors and actions; `POST /nodes/{n}/invoke` | Pull vs push, request/response over a stream, JSON Schema | `curl invoke` returns inspector JSON |
| 21b ⑂ ✅ | Stream routes: `streams[]` routing in the bus, `Deliver` over the agent socket, `@node.on_event`, `GET /api/v1/streams` (SSE) | Pub/sub routing, topic filters, per-consumer backpressure, SSE vs WebSocket | `smo` node prints `ru1`'s warn+ logs live |
| 21c ⑂ ✅ | C++ SDK: C ABI core (`ranlab.h`), C++17 wrapper, lock-free bounded queue, `Watched<T>`, same conformance suite as Python | ABI stability, lock-free queues, RAII, templates, real-time-safe APIs | A C++ dummy node reports stages and serves an inspector |
| 22 ✅ | netd capture: AF_PACKET TPACKET_V3 worker per port, per-VLAN/EtherType counters streamed to the api → `port.stats` | Raw sockets, mmap rings, VLAN auxdata, EtherTypes (eCPRI, PTP) | Counters move when nodes ping |
| 23 ✅ | pcapng ring (hand-written writer) + download endpoint + light decoder | Ring buffers, pcapng format, Wireshark | **README Phase 3 gate:** stages + pps over WebSocket; pcap opens in Wireshark |
| 23b ✅ | Deep decode: `tshark -r window.pcapng -T ek` on demand via `GET /ports/{p}/decode` | Dissectors, the ek JSON format, safe subprocesses (timeouts, no shell) | eCPRI and PTP frames decoded field by field |

### Track F · Frontend (README Phase 4)

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 24 ✅ | Vite + React + TS scaffold, generated API client, `useEvents` WebSocket hook | Codegen from OpenAPI, React hooks, typed clients | Page lists labs from the API |
| 25 ✅ | Topology view with React Flow, status colours, VLAN labels | Graph rendering, derived state | Live topology of two-node-vlan |
| 26 ✅ | Node view: stage timeline, metrics, inspector panels by `ui` hint | Component composition, schema-driven UI | Inspector table renders live |
| 27 ✅ | Traffic + Packages views; demo lab PTP GM + O-DU + O-RU | Upload flows, streaming lists, rate limiting | **README Phase 4 gate** |

### Track G · Runtime control and DevOps (README Phase 5)

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 28 ✅ | `PATCH /links/{link}`: live VLAN move, link down/up, netem (netd requests) | Runtime reconfiguration, tc qdiscs over netlink | Ping breaks and recovers without restarting nodes |
| 29 ✅ | Ship it: multi-arch images for api and netd (buildx), `setcap` in the netd image, `docker compose` for api + netd + web, release workflow to GHCR on tag | Multi-stage builds, multi-arch images, capabilities in containers, semantic versioning | `docker compose up` gives a working UI on a fresh machine |
| 30 ✅ | Polish: e2e matrix green, demo GIF, architecture doc, `v0.5.0` release | Release engineering, documentation | Public repo ready to show |
| 31 ✅ | (after the plan) A real 5G network as an example: OCUDU gNB, Open5GS core and srsUE on a ZeroMQ radio, as packages over base images built from source | Wrapping unmodified software as nodes, 5G SA attach (NGAP, GTP-U, NAS security), licence boundaries | The UE attaches and pings through GTP-U (`make ran-smoke`) |

## Company / internship version

Build the core on your own time and hardware. Keep the company-specialised version in a
**separate repo** that consumes only the released artifacts (REST API, SDKs, node packages),
and get written approval before you bring the core in.

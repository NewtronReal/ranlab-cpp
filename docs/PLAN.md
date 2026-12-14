# ranlab build plan: 30 phases

The README is the spec. This file is the order of work. Each phase is small (30–60 min),
ends with a **gate** you can check, and teaches a named set of **concepts**. Do not start a
phase until the previous gate passes (except at the marked fork points).

## Honest scope

30 phases is roughly 30–40 focused hours. In two days, *with real understanding*, the
realistic finish line is the **Phase 1 gate (P13)**: two containers ping on VLAN 100,
cannot reach VLAN 200, and `ranlab down` leaves nothing behind. That alone is a strong
GitHub demo. P14–P30 continue after that.

Deferred to a backlog (not in the 30): C++ SDK, OVS driver, NETCONF/gRPC probes, package signing.
Added on request: tshark deep decode (P23b) and node-to-node stream routes (P21b, see
`docs/design/streams.md`).

## Git workflow (use it from P1)

- `main` is always green. One branch per phase: `phase/NN-short-name`.
- Commits are small and signed off: `git commit -s -m "netfab: add veth helper"`.
- Merge with a PR (squash), even if you're alone. It builds a readable history.
- Tag at each README gate: `v0.0.1-p0` (foundations), `v0.1.0` (fabric), and so on.
- **Fork points** (work in parallel branches, merge later) are marked ⑂.

## Phases

### Track A · Foundations (README Phase 0)

| # | Phase | Concepts you learn | Gate |
|---|---|---|---|
| 1 | Repo skeleton: git, LICENSE (Apache-2.0), DCO, `go.mod`, Makefile, `.gitignore`, README rename | Open-source licensing, DCO vs CLA, Go modules, Make targets | `make build` and `make test` run (even with nothing in them) |
| 2 | `scripts/preflight.sh` | Kernel modules, network namespaces, `vlan_filtering`, netem, `trap` cleanup | All 8 checks print PASS/WARN; nothing `rl*` left behind |
| 3 | `schema/node.schema.json`, `schema/lab.schema.json`, `examples/labs/two-node-vlan.json` | JSON Schema, contracts-first design, `additionalProperties: false` | Example validates; a broken copy fails |
| 4 | Go lab loader + `ranlab validate <lab.json>` | Go structs and JSON tags, error wrapping, table-driven tests | `go test ./...` green, CLI rejects bad labs |
| 5 | CI: GitHub Actions running gofmt, vet, test, schema check | CI pipelines, YAML workflows, caching | Green check on a PR |

### Track B · Fabric (README Phase 1)

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 6 | **Learning phase:** build the lab by hand with `ip netns`, `ip link`, `bridge vlan`. Write it up in `docs/fabric-by-hand.md` | veth pairs, bridges, 802.1Q access vs trunk, PVID, untagged | Two netns ping on VLAN 100, not 200, all by hand |
| 7 | `internal/netfab`: hashed host names (`rl3fa91c02`), bridge create/delete via netlink | netlink vs shelling out, 15-char IFNAMSIZ limit, idempotency | Unit test for hashing; integration test in a throwaway netns |
| 8 | netfab: veth pair → move into netns → rename → MTU → up | `/proc/<pid>/ns/net`, `netns.Set`, Go `LockOSThread` | Integration test creates and verifies `fh0` inside a netns |
| 9 | netfab: VLAN access/trunk membership, `SwitchDriver` interface | Interfaces as extension points, bridge VLAN API | Integration test reproduces P6 ping result in Go |
| 10 | `internal/docker`: mgmt network, create/start/remove containers, get PID | Docker Engine API, Go SDK, labels for ownership | Container starts on `ranlab-mgmt-<lab>`, PID printed |
| 11 | `cmd/ranlab-init`: static binary that waits for interfaces then `exec`s | Static linking (`CGO_ENABLED=0`), `syscall.Exec`, PID 1 behaviour | Container waits until `fh0` appears, then runs its command |
| 12 | Reconciler v1: desired vs actual diff, `ranlab up` / `ranlab down` | Declarative vs imperative, reconcile loops, idempotent teardown | `up` twice is a no-op; `down` removes everything |
| 13 | `tests/e2e/two-node-vlan.sh` + run it in CI (GitHub runners have sudo) | E2E testing, privileged CI, cleanup on failure | **README Phase 1 gate.** Tag `v0.1.0` |

### Track C · Daemon and API

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 14 | `api/openapi.yaml` + `ranlabd` HTTP server; CLI becomes an API client | API-first design, OpenAPI 3, REST status codes | `curl` creates and deploys a lab |
| 15 | SQLite store + event bus with `seq` numbers | Embedded DBs, migrations, pub/sub | Events persist across a daemon restart |
| 16 | `GET /api/v1/ws` event stream with resume-from-seq | WebSockets, backpressure, at-least-once delivery | `websocat` shows events; reconnect resumes |

⑂ **Fork after P14:** the frontend (P24) only needs the OpenAPI spec, so it can start on its
own branch against a mock server, while P15–P23 continue.

### Track D · Packages (README Phase 2)

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 17 | `.rlpkg` import: zip-slip, symlink, size and count caps | Untrusted input handling, path traversal attacks | Unit tests with crafted malicious zips all rejected |
| 18 | Validation, capability allowlist, sha256 store, image build cache, `ranlab pkg build`, `examples/nodes/dummy-oru` | Content addressing, Docker build API, least privilege | **README Phase 2 gate:** dummy O-RU deploys from its zip |

⑂ P17–18 and P19–23 don't depend on each other; they can be parallel branches.

### Track E · Observability (README Phase 3)

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 19 | `proto/agent.proto` (include `Subscribe`/`Deliver` for P21b) + `internal/agenthub` (Unix socket per node, length-prefixed frames) | Protobuf, framing, socket-path identity | Go test client sends Hello, hub logs it |
| 20 | Python SDK: `connect()` no-op, `stage`, `stage_span`, `metric`, bounded queue thread | Non-blocking design, drop-oldest queues, context managers | Stages from a dummy node show up as events |
| 21 | Python SDK: inspectors and actions; `POST /nodes/{n}/invoke` | Pull vs push, request/response over a stream, JSON Schema | `curl invoke` returns inspector JSON |
| 21b ⑂ | Stream routes: `streams[]` in lab.json, router in the event bus, `Deliver` over the agent socket, `@node.on_event` in the SDK, `GET /api/v1/streams` (SSE) | Pub/sub routing, topic filters, fan-out, backpressure per consumer, SSE vs WebSocket | `smo` node prints `ru1`'s warn+ logs live; `curl -N` on the SSE endpoint shows the same |
| 22 | Capture: AF_PACKET worker per port, per-VLAN/EtherType counters → `port.stats` | Raw sockets, TPACKET_V3, VLAN auxdata, EtherTypes (eCPRI, PTP) | Counters move when nodes ping |
| 23 | pcapng ring + download endpoint + light decoder | Ring buffers, pcapng format, Wireshark | **README Phase 3 gate:** stages + pps over WebSocket; pcap opens in Wireshark |
| 23b | Deep decode: run `tshark -r window.pcapng -T ek` on demand, return decoded JSON via `GET /ports/{p}/decode` | Dissectors, the ek JSON format, running subprocesses safely (timeouts, no shell) | eCPRI and PTP frames decoded field by field |

### Track F · Frontend (README Phase 4)

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 24 | Vite + React + TS scaffold, generated API client, `useEvents` WebSocket hook | Codegen from OpenAPI, React hooks, typed clients | Page lists labs from the daemon |
| 25 | Topology view with React Flow, status colours, VLAN labels | Graph rendering, derived state | Live topology of two-node-vlan |
| 26 | Node view: stage timeline, metrics, inspector panels by `ui` hint | Component composition, schema-driven UI | Inspector table renders live |
| 27 | Traffic + Packages views; demo lab PTP GM + O-DU + O-RU | Upload flows, streaming lists, rate limiting | **README Phase 4 gate** |

### Track G · Runtime control and DevOps (README Phase 5)

| # | Phase | Concepts | Gate |
|---|---|---|---|
| 28 | `PATCH /links/{link}`: live VLAN move, link down/up, netem | Runtime reconfiguration, tc qdiscs | Ping breaks and recovers without restarting nodes |
| 29 | Ship it: multi-arch Dockerfile (buildx), `docker compose` for daemon + web, release workflow to GHCR on tag | Multi-stage builds, multi-arch images, semantic versioning, container registries | `docker compose up` gives a working UI on a fresh machine |
| 30 | Polish: e2e matrix green, demo GIF, architecture doc, `v0.5.0` release | Release engineering, documentation | Public repo ready to show |

## Company / internship version

The README's IP-ownership warning applies. Build the core on your own time and hardware.
Keep the company-specialised version in a **separate repo** that consumes only the released
artifacts (REST API, SDK, node packages), and get written approval before you bring the core in.

---

## Today (1–2 hours): Phases 1–4

Branch per phase, then merge to `main`.

### P1 · Repo skeleton (~20 min)
- [ ] `mv "README(3).md" README.md`
- [ ] `git init -b main`, set `user.name` / `user.email`
- [ ] Add `LICENSE` (Apache-2.0 text from apache.org) and `CONTRIBUTING.md` explaining DCO + `git commit -s`
- [ ] `go mod init github.com/<you>/ranlab`
- [ ] Create `cmd/ranlab/main.go` that prints a version string
- [ ] `Makefile` with `build`, `test`, `fmt`, `vet`, `clean`
- [ ] `.gitignore` (`bin/`, `*.rlpkg`, `node_modules/`, `*.pcapng`)
- [ ] First signed-off commit; create the GitHub repo and push
- **Understand:** why Apache-2.0 over MIT (patent grant); what `Signed-off-by` certifies.

### P2 · Preflight (~30 min)
- [ ] `scripts/preflight.sh` with `set -euo pipefail` and a `trap cleanup EXIT`
- [ ] The 8 checks from the README; helper functions `pass`, `fail`, `warn`
- [ ] Throwaway objects named `rlpf-*` only
- [ ] Run `sudo ./scripts/preflight.sh`, then `ip link | grep rl` → nothing
- **Understand:** what each kernel module does (bridge, veth, 8021q, sch_netem, af_packet).
- Install tshark first: `sudo dnf install -y wireshark-cli`. Reading pcap files needs no extra group; live capture with tshark would need the `wireshark` group, but ranlab captures with its own AF_PACKET workers.

### P3 · Schemas (~30 min)
- [ ] `schema/node.schema.json` and `schema/lab.schema.json` (draft 2020-12), from the README examples
- [ ] `additionalProperties: false` everywhere, VLAN range 1–4094, `mode` enum, interface name ≤ 15 chars
- [ ] Add `streams[]` to the lab schema and `logging` / `consumes` to the node schema now (see `docs/design/streams.md`), so the contract is right from v0 even though P21b implements it
- [ ] `examples/labs/two-node-vlan.json`: nodes a, b on VLAN 100; c on VLAN 200 (access)
- [ ] Check with `npx ajv-cli validate -s schema/lab.schema.json -d examples/labs/two-node-vlan.json --spec=draft2020`
- **Understand:** why schemas are contracts, and what bumping `schemaVersion` means.

### P4 · Go loader (stretch, ~30 min)
- [ ] `internal/lab/types.go` with structs that mirror the schema
- [ ] `Load(path)` using `json.Decoder.DisallowUnknownFields()`, plus semantic checks (unique node names, link refers to a real node, access needs `vlan`, trunk needs `vlans`)
- [ ] Table-driven tests in `internal/lab/load_test.go`
- [ ] `ranlab validate <file>` subcommand
- **Understand:** syntax validation (schema) vs semantic validation (cross-references).

**End of today:** tag `v0.0.1-p0` if P1–P3 are done. Tomorrow starts at P5 (CI), then the big one: P6, the fabric by hand.

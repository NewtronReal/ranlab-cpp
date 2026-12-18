# Changelog

Versions follow [semver](https://semver.org). A release is a `vX.Y.Z` tag: the
release workflow checks it against the versions in the source, publishes the
images to GHCR and attaches the compose files to a GitHub release.

## Unreleased

### Added
- A 5G standalone example: `examples/labs/ocudu-zmq.json` with the packages
  `open5gs-core`, `ocudu-gnb` and `srsue`. They are FROM base images that
  `scripts/ran-images.sh` builds from pinned upstream source (OCUDU 26.10,
  Open5GS 2.7.6, srsRAN 4G 23.11); ranlab ships the recipes, not the binaries.
- `scripts/ran-smoke.sh` (`make ran-smoke`): the three nodes on Docker
  networks without root. The UE attaches and pings the UPF through GTP-U.

### Known limits
- Running that lab under ranlab's real fabric needs root, and has not been run
  yet. In the dry stand-in the nodes get no lab interfaces, so they fail at
  `boot`.

## 0.5.0 (unreleased)

The first release. It covers the README's four gates: a VLAN fabric, nodes with
an SDK, traffic visibility, and the fronthaul demo lab.

### Fabric (ranlab-netd, C++17)
- Linux bridge per lab switch with VLAN filtering; access and trunk ports; MTU.
  veth pairs whose node end is moved into the node's network namespace.
- rtnetlink spoken directly (no `ip`/`tc` subprocesses); every operation is an
  idempotent *ensure*.
- `tc netem` impairments (delay, jitter, loss, rate) per port.
- AF_PACKET TPACKET_V3 capture on every port: counters by direction, VLAN and
  ethertype, and pcapng rings handed to the API as file descriptors.
- A length-prefixed JSON protocol over a Unix socket; peers checked with
  `SO_PEERCRED`; only `rl*`/`rlbr-*` interfaces it can trace to a lab.

### Controller (ranlab-api and the `ranlab` CLI, Python)
- Lab files validated by JSON Schema plus semantic checks. Deploy and destroy
  reconcile Docker and the fabric; a deploy repairs drift.
- Node packages (`.rlpkg`), checked as untrusted input and built into images
  cached by digest.
- `ranlab-init` as PID 1 in nodes: it waits for the lab interfaces before
  starting the node.
- Agent hub: one socket per node for the Python and C++ SDKs (stages, metrics,
  logs, events, APIs, inspectors, actions), and stream routes between nodes.
- REST API (OpenAPI), RFC 9457 errors, an SQLite event log, and a WebSocket that
  resumes by sequence number.
- Per-port rates; packet lists; tshark decode with display filters, sandboxed and
  rate-limited.
- `PATCH /labs/{lab}/links/{link}`: move VLANs, take links down or up, and change
  impairments on a running lab.

### Web UI (React, TypeScript)
- Labs, live topology with port rates, node view (stages, metrics, inspectors,
  schema-driven actions, logs), traffic and decode, packages and upload, and a
  link editor.

### Shipping
- `ranlab-api` and `ranlab-netd` images for amd64 and arm64. netd runs as an
  unprivileged user with exactly four file capabilities.
- `compose.yaml`, plus `compose.dry.yaml` to try the UI without root.

### Known limits
- The API has no authentication: keep it on 127.0.0.1.
- The end-to-end suite that needs root (`make e2e`) runs in CI only.

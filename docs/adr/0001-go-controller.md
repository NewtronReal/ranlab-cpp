# ADR 0001: Go for the controller, CLI and ranlab-init

- **Status:** superseded by [ADR 0002](0002-cpp-python-split.md)
- **Date:** 2026-12-16

## Context

The controller (`ranlabd`) is mostly systems work: netlink (veths, bridges,
VLANs, netem), entering container network namespaces, AF_PACKET capture on
every port at fronthaul rates, and many concurrent Unix-socket and WebSocket
clients. It must run with `CAP_NET_ADMIN` and `CAP_NET_RAW` only, and it ships
an entrypoint wrapper (`ranlab-init`) into every node container, including
vendor images that have no interpreter.

The alternative considered was Python (FastAPI + pyroute2 + docker-py), which
the author already knows and which is common in O-RAN tooling.

## Decision

Write `ranlabd`, the `ranlab` CLI and `ranlab-init` in Go.

Python remains the language of the node SDK, the example nodes, test and
validation scripts, and any downstream tooling, which talks to the REST API.

## Consequences

- `ranlab-init` is a static binary that runs in any image, even `FROM scratch`.
  A Python version would need an interpreter in every node image.
- Capabilities are granted to one binary (`setcap ... bin/ranlabd`). With
  Python they would attach to the interpreter, and so to every Python script
  on the host.
- Capture can use all CPU cores (goroutines, gopacket's TPACKET_V3 rings)
  instead of being limited by the GIL.
- We can reuse patterns from Go projects in the same space: containerlab,
  Docker, CNI plugins, `vishvananda/netlink`.
- Cost: the author is learning Go during the project, which slows the first
  phases. Code is explained against Python and C++ equivalents to offset this.
- Cross-language contracts (`schema/`, `proto/`, `api/openapi.yaml`) keep the Go
  and Python sides consistent; shared fixtures are tested from both.

# ADR 0002: C++ privileged core, Python controller

- **Status:** accepted (dependency choices refined by [ADR 0003](0003-fewer-dependencies.md))
- **Date:** 2026-12-17
- **Supersedes:** [ADR 0001](0001-go-controller.md)

## Context

ADR 0001 chose Go for one controller process. The project is also meant to
show C/C++ systems skills and to be adopted by companies whose node software
is C and C++, and whose tooling is often Python. Python alone was rejected in
ADR 0001 for three reasons: capabilities would attach to the interpreter, the
GIL limits packet capture, and `ranlab-init` must be a static binary.

## Decision

Split the controller into two processes (privilege separation):

- **`ranlab-api`** (Python, FastAPI), unprivileged: REST and WebSocket API,
  lab loading and validation, reconciler, Docker (docker-py), SQLite store,
  event bus, package import, agent hub, API catalog, stream routes, CLI.
- **`ranlab-netd`** (C++17), the only process with capabilities
  (`NET_ADMIN`, `NET_RAW`, `SYS_ADMIN` via `setcap`): veths, bridges, VLANs,
  namespaces and netem over rtnetlink; AF_PACKET capture, counters and pcapng.
  It listens on a Unix socket for small protobuf requests (`proto/netd.proto`),
  only acts on objects named `rl*`/`rlbr-*`, and validates every request.

`ranlab-init` is written in C and linked statically. The node SDKs are C++
(with a C ABI) and Python.

## Consequences

- Capabilities belong to one small C++ binary, not to the Python interpreter.
- Capture runs in C++ on all cores; Python only sees per-second counters and
  sampled packet summaries.
- The privileged process never parses untrusted input (package zips, user
  JSON, HTTP). Python, which is memory safe, does that before anything
  reaches netd. This limits the cost of a C++ memory bug.
- Two processes mean an IPC contract (`proto/netd.proto`) that is versioned
  like the other contracts, and two things to deploy.
- The Go prototype (phases 1-4) lives on in the original repository,
  [NewtronReal/ranlab](https://github.com/NewtronReal/ranlab) (tag `go-prototype`).
  This repository, `ranlab-cpp`, continues from the same history with the
  C++/Python split; the Go code was removed once the Python port reached the
  same behaviour.

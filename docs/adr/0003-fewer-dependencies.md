# ADR 0003: speak the kernel and wire formats directly

- **Status:** accepted
- **Date:** 2026-12-17

## Context

ADR 0002 named libmnl (netlink), protobuf (api <-> netd and the SDK wire) and libpcap
(pcapng) as dependencies. Each needs system packages on every developer machine and
CI runner, and the project's goal is to understand and debug every layer. The
formats involved are small and stable: rtnetlink messages are a header plus
type-length-value attributes, pcapng needs three block types, and the messages
between processes are a handful of small records.

## Decision

- **Netlink:** build and parse rtnetlink messages in `netd/src/netlink/` using only
  the kernel's UAPI headers (`<linux/rtnetlink.h>`, `<linux/if_link.h>`,
  `<linux/if_bridge.h>`). Extended ACKs are enabled so kernel error text reaches logs.
- **IPC (api <-> netd) and the SDK wire:** length-prefixed JSON (4-byte big-endian
  length, then a UTF-8 JSON object), documented in `proto/*.md` with JSON Schemas.
  C++ uses nlohmann/json (fetched, hash-checked); Python uses the standard library.
- **pcapng:** written directly (Section Header, Interface Description and Enhanced
  Packet blocks).

## Consequences

- No system packages beyond a compiler, CMake and Ninja; CI stays simple.
- Every byte on the wire is readable: `strace -e trace=sendmsg`, `socat`, or a hex
  dump shows the actual JSON and netlink attributes.
- JSON is larger and slower than protobuf. The api <-> netd traffic is control-plane
  only (a few messages per lab change, counters once a second), so this does not
  matter. Packet data never crosses this socket as JSON per frame.
- Hand-written parsers must be tested carefully: unit tests for message layout and
  integration tests against the real kernel.

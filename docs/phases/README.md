# Phase guides

One page per phase: what was built, the concepts behind it, the problems hit while
building it, and how to debug that part when it breaks. Read them in order; each
assumes the ones before it.

| Phase | Guide |
|---|---|
| 1 | [Repo skeleton](01-repo-skeleton.md) |
| 2 | [Host preflight](02-preflight.md) |
| 3 | [Schemas](03-schemas.md) |
| 4 | [Lab loader (Python)](04-lab-loader.md) |
| 4b | [netd C++ skeleton](04b-netd-skeleton.md) |
| 5 | [Continuous integration](05-ci.md) |
| 6 | [The fabric by hand](06-fabric-by-hand.md) |
| 7 | [rtnetlink in C++](07-netd-netlink.md) |
| 8 | [Plugging a cable into a node](08-netd-veth.md) |
| 9 | [VLANs and the SwitchDriver](09-netd-vlans.md) |
| 10 | [Nodes as Docker containers](10-docker.md) |
| 11 | [ranlab-init, a tiny PID 1 in C](11-init.md) |
| 12 | [netd as a server; `ranlab up` / `down`](12-netd-server.md) |
| 13 | [The end-to-end test](13-e2e.md) |
| 14 | [ranlab-api (FastAPI)](14-api.md) |
| 15 | [SQLite store and the event bus](15-store-events.md) |
| 16 | [The WebSocket event stream](16-websocket.md) |
| 17 | [Reading .rlpkg packages as untrusted input](17-rlpkg-import.md) |
| 18 | [Package nodes: manifest, store, image cache](18-packages.md) |
| 19 | [The agent protocol and the agent hub](19-agent-hub.md) |
| 20 | [The Python SDK](20-python-sdk.md) |
| 21 | [Inspectors, actions and invoke](21-inspectors.md) |
| 21b | [Stream routes (node-to-node events)](21b-stream-routes.md) |
| 21c | [The C++ SDK and the shared conformance suite](21c-cpp-sdk.md) |
| 22 | [Capture on every port and `port.stats`](22-capture.md) |
| 23 | [pcapng rings, download, and a light decoder](23-pcapng.md) |
| 23b | [Deep decode with tshark](23b-tshark.md) |
| 24 | [Web UI scaffold, generated client, live events](24-web-scaffold.md) |
| 25 | [Live topology view](25-topology.md) |
| 26 | [Node view: stages, metrics, inspectors, actions](26-node-view.md) |
| 27 | [Traffic and Packages views, the demo lab (Phase 4 gate)](27-traffic-packages-demo.md) |
| 28 | [Runtime link changes: VLAN move, up/down, netem](28-runtime-links.md) |
| 29 | [Ship it: images, compose, release](29-ship-it.md) |
| 30 | [Polish: runtime-change check, architecture, demo, 0.5.0, handover](30-polish.md) |
| 31 | [A real 5G network: OCUDU, Open5GS, srsUE](31-ocudu.md) |

Architecture decisions are in [../adr](../adr). The order of work is in [../PLAN.md](../PLAN.md).

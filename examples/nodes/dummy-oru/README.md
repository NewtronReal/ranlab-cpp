# dummy-oru

A simulated O-RAN radio unit for ranlab labs. It has a fronthaul port (`fh0`, trunk,
VLANs 100/101, MTU 9000) and an M-Plane port (`mp0`, access VLAN 200), walks through
the stages `boot → netconf-up → ptp-locked → carrier-active`, then logs a heartbeat.

Build the package: `ranlab pkg build examples/nodes/dummy-oru`. Because `node.json` declares
`"sdk": {"language": "python"}`, the build adds the installed ranlab Python SDK to the
zip as `context/ranlab/` (the directory itself is not changed).

# Phase 2: host preflight

## What was built
`scripts/preflight.sh` (`make preflight`): checks architecture, Docker Engine, kernel
modules (bridge, veth, 8021q, sch_netem, af_packet), VLAN filtering, netem, AF_PACKET,
namespaces and optional tools. Without root it runs the network checks inside a user
namespace.

## Concepts
- **veth**: a virtual cable; two interfaces, frames in one come out the other.
- **bridge**: a software switch. With `vlan_filtering 1` it enforces 802.1Q VLANs.
- **access vs trunk**: an access port carries one VLAN untagged (PVID + untagged); a
  trunk carries several VLANs tagged. `8021q` gives the node `fh0.100` sub-interfaces.
- **netem**: a queueing discipline that adds delay, jitter, loss.
- **AF_PACKET**: raw sockets that see whole Ethernet frames (what tcpdump uses).
- **network namespace**: a separate network stack; every container has one.
- **user namespace**: lets an ordinary user be "root" over a private network stack,
  which is why the checks need no sudo.
- **bash safety**: `set -euo pipefail`, `trap cleanup EXIT`, and why `cmd | grep -q`
  can fail under pipefail.

## Problems hit
- Fedora's Docker (Moby) leaves `Platform.Name` empty; Docker is identified by its
  `Engine` component instead.
- `ip netns add` fails inside a user namespace (it writes `/run/netns`); a nested
  `unshare --net` is used there.
- A child process cannot change the parent's counters; the parent counts `FAIL` lines.

## Debugging
- Run it: `./scripts/preflight.sh`, and `sudo ./scripts/preflight.sh` for the host path.
- Leftovers: `ip link | grep rl`, `ip netns list`. Remove with `ip link del <name>`.
- Trace a bash script: `bash -x scripts/preflight.sh`.
- Missing module: `modinfo <mod>`, `lsmod | grep <mod>`, `sudo modprobe <mod>`.

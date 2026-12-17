# Phase 9: VLANs over netlink, and the SwitchDriver interface

## What was built
- `netd/src/netfab/switch_driver.*`: `SwitchDriver` (abstract class) and
  `LinuxBridgeDriver`: `ensure_switch`, `delete_switch`, `attach_port` (set master),
  `set_port_vlans` (access or trunk), plus `validate(VlanConfig)`.
- Bridges are created with `default_pvid 0`, so new ports join no VLAN.
- An integration test that rebuilds the Phase 6 lab through this code, and a fixed,
  meaningful isolation check (also applied to `scripts/fabric-by-hand.sh`).
- Shared test helpers in `tests/integration/testutil.hpp` (`sh`, `FakeNode`).

## Concepts
- **Bridge VLANs live in the `AF_BRIDGE` family.** `bridge vlan add dev P vid 100 pvid
  untagged` is `RTM_SETLINK` with `ifi_family = AF_BRIDGE`, the port's index, and
  `IFLA_AF_SPEC { IFLA_BRIDGE_VLAN_INFO {flags, vid} ... }`. Removal is `RTM_DELLINK`.
  Flags: `PVID` (untagged ingress joins this VLAN), `UNTAGGED` (egress strips the tag),
  `RANGE_BEGIN/END` (a range in two entries).
- **Replace semantics.** `set_port_vlans` clears 1-4094 in one range message and then
  adds the wanted VLANs, so the result never depends on the previous state. The cost
  is a microsecond gap; adding before removing would avoid it (Phase 28).
- **Attaching** a port is `RTM_NEWLINK` with `IFLA_MASTER = bridge ifindex`.
- **Virtual interfaces in C++:** `SwitchDriver` has pure virtual functions and a
  virtual destructor (so deleting through a base pointer runs the right destructor);
  `LinuxBridgeDriver` is `final`. An OVS driver would be a second implementation.
- **Tests that can fail.** A negative test ("a cannot reach c") must fail only for the
  reason under test. With `a` and `c` on different subnets and no route, it would
  pass even with VLANs broken. Fix: same subnet, plus a control that moves `c` onto
  VLAN 100 and expects success.

## Problems hit
- The vacuous negative test above, inherited from the README's acceptance test idea.
  Caught by reading the test, not by running it: every run was green.

## Debugging
- `bridge vlan show` / `bridge -d vlan show dev <port>`: per-port VLANs and flags.
- `bridge link show`: which ports belong to which bridge, and their state.
- `bridge fdb show br <bridge>`: learned MACs per port and VLAN. If a MAC is missing,
  frames are not arriving at that port at all.
- Ping fails inside one VLAN: check the node side (`ip -d link show eth1` inside the
  node, sub-interface present and UP on trunks), then the host side (`bridge vlan
  show dev rlXXXX`), then `tcpdump -e -i rlXXXX` to see whether tagged frames arrive.
- Ping works across VLANs when it should not: a port has VLAN 1 or overlapping VLANs;
  `bridge vlan show` will show it.

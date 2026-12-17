# Phase 6: the fabric by hand

## What was built
`scripts/fabric-by-hand.sh` (`make fabric-demo`) and [docs/fabric-by-hand.md](../fabric-by-hand.md):
four nodes, one VLAN-filtering bridge, access and trunk ports, reachability checks, and
a capture that shows tags appear on the trunk and disappear on access ports. Runs in CI.

## Concepts
- Everything in [the write-up](../fabric-by-hand.md): namespace = node, veth = cable,
  bridge = switch, pvid/untagged = access port, tagged = trunk, `8021q` sub-interfaces.
- **Self-cleaning environments:** `unshare --user --map-root-user --net --mount` gives a
  private network and mount namespace; when the last process exits, the kernel removes
  every interface in it. No cleanup code can be forgotten.
- **Private `/run`:** mounting a tmpfs on `/run` inside the mount namespace lets
  `ip netns add` work without touching the real `/run/netns`.

## Problems hit
- (Fixed in Phase 9) The first version checked "a cannot reach c" with a and c on
  different subnets, which fails even without VLANs. c now also has an address in a's
  subnet, and a control step moves c onto VLAN 100 and expects success.
- tcpdump printed nothing because its errors were sent to `/dev/null`. Unhidden, the
  error was: it drops privileges to uid 72 (`tcpdump`), which does not exist in the user
  namespace. `-Z root` keeps it as the namespace's root, which has no host power.
  Lesson: never discard an error you have not read.
- Ubuntu 24.04 (GitHub runners) blocks unprivileged user namespaces with AppArmor;
  CI sets `kernel.apparmor_restrict_unprivileged_userns=0` first.

## Debugging
- `bridge vlan show`: which VLANs each port carries, and which is the pvid.
- `bridge fdb show br rlbr0`: which MAC the switch learned on which port and VLAN.
- `ip -d link show rl-a`: details, including `master rlbr0` and veth peer info.
- `tcpdump -e -n -i <port>`: see tags; capture on both ends of a veth to find where a
  frame is dropped.
- "unshare: write failed /proc/self/uid_map: Operation not permitted": user namespaces
  are restricted on this host (see the AppArmor sysctl above, or `sysctl user.max_user_namespaces`).

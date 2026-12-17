# The lab fabric, by hand

`scripts/fabric-by-hand.sh` (`make fabric-demo`) builds a small lab with nothing but
`ip` and `bridge` commands, checks who can reach whom, and captures VLAN tags on the
wire. It is the manual version of what `ranlab-netd` automates from Phase 7 on. It
needs no root: it runs in a private user, network and mount namespace that vanishes
when the script exits.

## Topology

```
              rlbr0  (bridge, vlan_filtering 1)
   ┌──────────┬──────────┬──────────┬──────────────┐
  rl-a       rl-b       rl-c       rl-d          host ends of the veths
 access 100 access 100 access 200 trunk 100,200
   │          │          │          │
  eth1       eth1       eth1       eth1 ── eth1.100, eth1.200   (inside each node)
  [a]        [b]        [c]        [d]                          network namespaces
```

## The commands, and what each one does

| Step | Command | Meaning |
|---|---|---|
| node | `ip netns add a` | A new network stack. A container is a process running in one. |
| switch | `ip link add rlbr0 type bridge vlan_filtering 1` | A software switch that enforces VLANs. Without `vlan_filtering` it ignores tags. |
| cable | `ip link add rl-a type veth peer name eth1 netns a` | A veth pair; one end stays on the host, the peer is created directly inside `a`. |
| plug in | `ip link set rl-a master rlbr0` | The host end becomes a bridge port. |
| clean port | `bridge vlan del dev rl-a vid 1` | Every port starts in VLAN 1 untagged; leaving it would connect every port. |
| access | `bridge vlan add dev rl-a vid 100 pvid untagged` | Untagged frames from `a` belong to VLAN 100 (**pvid**); VLAN 100 frames leave toward `a` **untagged**. |
| trunk | `bridge vlan add dev rl-d vid 100` (and 200) | VLANs 100 and 200 cross this port **tagged**. |
| sub-interface | `ip -n d link add link eth1 name eth1.100 type vlan id 100` | Inside `d`: send and receive VLAN 100 tagged, deliver untagged to the IP stack (`8021q`). |
| look | `bridge vlan show` | The switch's VLAN table per port. |
| watch | `tcpdump -i rl-d -e -n icmp` | `-e` prints the Ethernet header, including `vlan 100`. |

## What the run shows

```
PASS  a -> 10.0.100.2  ok        same VLAN
PASS  a -> 10.0.200.3  blocked   the bridge never forwards between VLANs
PASS  d -> 10.0.100.1  ok        tagged on the trunk, untagged on a's access port
PASS  d -> 10.0.200.3  ok
```

On the trunk port the capture shows `ethertype 802.1Q (0x8100) ... vlan 100`; on the
access port to `a` the same ping has no tag.

## Try it yourself

Drop into the same environment and experiment:

```sh
unshare --user --map-root-user --net --mount bash
mount -t tmpfs none /run && mkdir /run/netns
# ...paste commands from the script, then try:
bridge vlan del dev rl-b vid 100 && bridge vlan add dev rl-b vid 200 pvid untagged   # move b to VLAN 200
ip link set rl-a down        # "pull the cable": a loses carrier
tc qdisc add dev rl-a root netem delay 20ms   # add latency toward a
exit                          # everything disappears
```

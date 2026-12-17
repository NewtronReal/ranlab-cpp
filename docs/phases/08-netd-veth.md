# Phase 8: plugging a cable into a node (veth + namespaces)

## What was built
- `netd/src/netfab/netns.*`: `Netns`, an RAII handle on a network namespace file
  (`/proc/<pid>/ns/net`, `/run/netns/<name>`), and `open_socket_in(ns)`.
- `netd/src/netfab/port.*`: `create_port()` makes a veth pair whose node end is created
  directly inside the node's namespace with its final name and MTU, sets the host
  alias, and brings both ends up; `delete_port()`; `set_node_link_up()`.
- Links are now addressed by **name** (`IFLA_IFNAME` with index 0) instead of
  `if_nametoindex()`, so the same code works in any namespace.
- 5 integration tests using a forked child process as a stand-in container.

## Concepts
- **A namespace is a file.** `/proc/<pid>/ns/net` names the network namespace of a
  process. Opening it gives a file descriptor; while it is open, the namespace stays
  alive even if every process in it exits.
- **Creating straight into a namespace.** `IFLA_NET_NS_FD` inside `VETH_INFO_PEER`
  tells the kernel to create the peer in another namespace. Equivalent to
  `ip link add rlX mtu 9000 type veth peer name fh0 mtu 9000 netns <fd>`. The node end
  never exists on the host, so its name cannot clash with host interfaces.
- **Sockets belong to a namespace.** A netlink socket talks to the namespace it was
  created in, forever. To configure inside a node, netd does `setns()` into it,
  opens a socket, and `setns()`s back.
- **`setns` is per thread.** Only the calling thread moves. Reading the current
  namespace uses `/proc/thread-self/ns/net`. If returning fails, netd aborts: a thread
  stuck in the wrong namespace would silently configure the wrong network.
- **All or nothing.** If any step after creating the veth fails, `create_port` deletes
  it, so there are no half-made ports for the reconciler to trip over.
- **Explicit includes.** `AF_UNSPEC` compiled in one file only because another header
  happened to include `<sys/socket.h>`. Include what you use.

## Problems hit
- Missing `<sys/socket.h>` in the new file (see above).
- `VETH_INFO_PEER` is not a plain list of attributes (it starts with an `ifinfomsg`),
  so `begin_nested()` gained a switch to leave `NLA_F_NESTED` off for it.

## Debugging
- Look inside a process's namespace: `sudo nsenter --net=/proc/<pid>/ns/net ip link`
  (for Docker: `docker inspect -f '{{.State.Pid}}' <container>`).
- Which namespace is a process in? `readlink /proc/<pid>/ns/net` prints `net:[inode]`;
  equal inodes mean the same namespace.
- Find the other end of a veth: inside the node `ip link show fh0` prints `fh0@if12`;
  interface index 12 on the host is the peer (`ip link | grep '^12:'`).
- Port created but no traffic: check both ends are `UP`/`LOWER_UP`, the MTU matches,
  and (from Phase 9) the VLAN membership with `bridge vlan show`.

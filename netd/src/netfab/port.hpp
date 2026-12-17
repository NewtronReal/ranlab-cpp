// Node ports: the veth "cable" between a node's namespace and the lab switch.
#pragma once

#include <cstdint>
#include <string>

#include "common/status.hpp"
#include "netfab/netns.hpp"
#include "netlink/socket.hpp"

namespace ranlab::netfab {

struct PortSpec {
    std::string host_name;    // host end, e.g. port_name(lab, node, iface): must be rl*
    std::string node_ifname;  // name inside the node, e.g. "fh0"
    std::uint32_t mtu = 1500;
    std::string alias;  // e.g. port_alias(lab, node, iface)
};

// Creates the veth pair. The node end is created directly inside `node_ns` with its
// final name, so it never exists on the host under a temporary name. Sets the MTU
// on both ends, sets the alias on the host end and brings both ends up.
// On failure, anything already created is removed.
Status create_port(netlink::Socket& host_nl, const Netns& node_ns, const PortSpec& spec);

// Deletes a port by its host end. The kernel removes the peer with it.
// Idempotent: succeeds if the port is already gone.
Status delete_port(netlink::Socket& host_nl, const std::string& host_name);

// Brings an interface inside a node's namespace up or down (e.g. "fh0"). Any valid
// interface name is accepted here: the namespace is the node's, not the host's.
Status set_node_link_up(const Netns& node_ns, const std::string& ifname, bool up);

}  // namespace ranlab::netfab

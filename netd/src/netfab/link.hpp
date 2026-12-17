// Link operations on the host side of the lab, through rtnetlink.
//
// Every function refuses names that are not netd-managed (see is_managed_name), and
// the delete and "ensure" operations are idempotent, so the reconciler can repeat
// them safely after a crash or restart.
#pragma once

#include <string>

#include "common/status.hpp"
#include "netlink/socket.hpp"

namespace ranlab::netfab {

// Returns the interface index of `name` in this network namespace, or ENODEV.
Result<int> link_index(const std::string& name);

// Creates a bridge with VLAN filtering on. Fails with EEXIST if the name is taken.
Status create_bridge(netlink::Socket& nl, const std::string& name);

// Creates the bridge unless one with this name already exists (idempotent).
Status ensure_bridge(netlink::Socket& nl, const std::string& name);

// Brings a link up or down (like `ip link set NAME up|down`).
Status set_link_up(netlink::Socket& nl, const std::string& name, bool up);

// Sets the interface alias (like `ip link set NAME alias TEXT`).
Status set_alias(netlink::Socket& nl, const std::string& name, const std::string& alias);

// Deletes a link. Succeeds if it is already gone (idempotent).
Status delete_link(netlink::Socket& nl, const std::string& name);

namespace detail {
// The same operations without the rl* check, for use inside a node's namespace,
// where interface names belong to the node (fh0, eth1). Never call these with a
// socket in the host namespace.
Status set_up_by_name(netlink::Socket& nl, const std::string& name, bool up);
}  // namespace detail

}  // namespace ranlab::netfab

// Interface names for lab objects.
//
// Linux limits interface names to 15 characters (IFNAMSIZ is 16 with the NUL), too
// short for "<lab>-<node>-<iface>". So host-side names are a short prefix plus a
// hash, and the readable identity goes into the interface alias (ip link shows it).
#pragma once

#include <cstdint>
#include <string>

namespace ranlab::netfab {

// 32-bit FNV-1a: tiny, fast, well distributed; not cryptographic, and it doesn't
// need to be. Names are checked for collisions through their alias.
std::uint32_t fnv1a32(const std::string& data);

// "rlbr-" + 8 hex digits, e.g. rlbr-7c1e04aa (13 characters).
std::string bridge_name(const std::string& lab, const std::string& sw);

// "rl" + 8 hex digits, e.g. rl3fa91c02 (10 characters): host end of a node port.
std::string port_name(const std::string& lab, const std::string& node, const std::string& iface);

// Alias stored on a host interface: "ranlab:<lab>/<node>/<iface>" or "ranlab:<lab>/<switch>".
std::string port_alias(const std::string& lab, const std::string& node, const std::string& iface);
std::string bridge_alias(const std::string& lab, const std::string& sw);

// True if netd may create, change or delete an interface with this name. netd
// refuses everything else, so a bug or a bad request cannot touch eth0 or docker0.
bool is_managed_name(const std::string& name);

// True if the name is a valid Linux interface name (1-15 chars, no '/', no spaces).
bool is_valid_ifname(const std::string& name);

}  // namespace ranlab::netfab

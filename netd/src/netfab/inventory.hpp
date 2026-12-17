// What exists right now: links and bridge-port VLANs, read back from the kernel.
//
// netd never trusts a cache of what it believes it created. Before changing
// anything it asks the kernel, so a restart, a crash or a manual `ip link del`
// can't leave it working from a wrong picture.
#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include "common/status.hpp"
#include "netlink/socket.hpp"

namespace ranlab::netfab {

struct LinkInfo {
    int index = 0;
    std::string name;
    std::string alias;  // "ranlab:<lab>/..." on links netd made
    std::string kind;   // "bridge", "veth", ... ("" for plain devices like lo)
    int master = 0;     // ifindex of the bridge this link is attached to, or 0
    bool up = false;    // administratively up (IFF_UP)
    std::uint32_t mtu = 0;
};

// All links in the socket's namespace (RTM_GETLINK dump).
Result<std::vector<LinkInfo>> list_links(netlink::Socket& nl);

// One link by name; ENODEV if it doesn't exist.
Result<LinkInfo> get_link(netlink::Socket& nl, const std::string& name);

struct VlanEntry {
    std::uint16_t vid = 0;
    bool pvid = false;      // untagged ingress joins this VLAN
    bool untagged = false;  // egress leaves without a tag
    bool operator==(const VlanEntry& o) const {
        return vid == o.vid && pvid == o.pvid && untagged == o.untagged;
    }
};

// A bridge port's VLANs, sorted by vid (AF_BRIDGE dump with RTEXT_FILTER_BRVLAN).
Result<std::vector<VlanEntry>> port_vlans(netlink::Socket& nl, const std::string& port);

}  // namespace ranlab::netfab

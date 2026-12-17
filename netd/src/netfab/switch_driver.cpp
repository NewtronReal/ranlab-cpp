#include "netfab/switch_driver.hpp"

#include <linux/if_bridge.h>
#include <linux/if_link.h>
#include <linux/rtnetlink.h>
#include <sys/socket.h>

#include <cerrno>
#include <set>

#include "netfab/link.hpp"
#include "netfab/names.hpp"

namespace ranlab::netfab {
namespace {

constexpr std::uint16_t kMinVlan = 1;
constexpr std::uint16_t kMaxVlan = 4094;

// One RTM_SETLINK (add) or RTM_DELLINK (remove) message in the AF_BRIDGE family,
// carrying bridge_vlan_info entries inside IFLA_AF_SPEC. Like `bridge vlan add|del`.
// The AF_BRIDGE handler finds the port by index only, so we look it up here; netd's
// bridge ports always live in the host namespace this thread is in.
Status vlan_request(netlink::Socket& nl, std::uint16_t type, const std::string& port,
                    const std::vector<bridge_vlan_info>& entries, const std::string& what) {
    auto idx = link_index(port);
    if (!idx.ok()) return idx.status();
    netlink::Message m(type, NLM_F_REQUEST | NLM_F_ACK);
    ifinfomsg ifi{};
    ifi.ifi_family = AF_BRIDGE;
    ifi.ifi_index = idx.value();
    m.put_header(ifi);
    const auto spec = m.begin_nested(IFLA_AF_SPEC);
    for (const auto& e : entries) m.put_attr(IFLA_BRIDGE_VLAN_INFO, &e, sizeof e);
    m.end_nested(spec);
    return nl.request(m, what);
}

bridge_vlan_info vlan_info(std::uint16_t vid, std::uint16_t flags) {
    bridge_vlan_info v{};
    v.vid = vid;
    v.flags = flags;
    return v;
}

}  // namespace

Status validate(const VlanConfig& cfg) {
    auto bad = [](std::uint16_t v) { return v < kMinVlan || v > kMaxVlan; };
    if (cfg.mode == VlanConfig::Mode::kAccess) {
        if (bad(cfg.access_vlan)) return Status::error(EINVAL, "access VLAN", "must be 1-4094");
        if (!cfg.trunk_vlans.empty()) {
            return Status::error(EINVAL, "access port", "takes one VLAN, not a list");
        }
        return Status();
    }
    if (cfg.trunk_vlans.empty()) return Status::error(EINVAL, "trunk port", "needs VLANs");
    std::set<std::uint16_t> seen;
    for (const auto v : cfg.trunk_vlans) {
        if (bad(v))
            return Status::error(EINVAL, "trunk VLAN " + std::to_string(v), "must be 1-4094");
        if (!seen.insert(v).second) {
            return Status::error(EINVAL, "trunk VLAN " + std::to_string(v), "listed twice");
        }
    }
    return Status();
}

Status LinuxBridgeDriver::ensure_switch(const std::string& name, const std::string& alias) {
    if (Status s = ensure_bridge(nl_, name); !s.ok()) return s;
    if (!alias.empty()) {
        if (Status s = set_alias(nl_, name, alias); !s.ok()) return s;
    }
    return set_link_up(nl_, name, true);
}

Status LinuxBridgeDriver::delete_switch(const std::string& name) { return delete_link(nl_, name); }

Status LinuxBridgeDriver::attach_port(const std::string& sw, const std::string& port) {
    const std::string what = "attach " + port + " to " + sw;
    if (!is_managed_name(sw) || !is_managed_name(port)) {
        return Status::error(EPERM, what, "netd only manages interfaces named rl*");
    }
    auto br = link_index(sw);
    if (!br.ok()) return br.status();
    // ip link set PORT master SW
    netlink::Message m(RTM_NEWLINK, NLM_F_REQUEST | NLM_F_ACK);
    ifinfomsg ifi{};
    ifi.ifi_family = AF_UNSPEC;
    m.put_header(ifi);
    m.put_string(IFLA_IFNAME, port);
    m.put_u32(IFLA_MASTER, static_cast<std::uint32_t>(br.value()));
    return nl_.request(m, what);
}

Status LinuxBridgeDriver::set_port_vlans(const std::string& port, const VlanConfig& cfg) {
    const std::string what = "set VLANs on " + port;
    if (!is_managed_name(port)) {
        return Status::error(EPERM, what, "netd only manages interfaces named rl*");
    }
    if (Status s = validate(cfg); !s.ok()) return Status::error(s.code(), what, s.message());

    // Replace = remove every VLAN (one range entry, 1-4094), then add the wanted ones.
    // The kernel ignores VLANs in the range that the port does not have. Traffic on
    // the port pauses for the microseconds between the two messages; Phase 28 can
    // make live moves seamless by adding before removing.
    const std::vector<bridge_vlan_info> all = {
        vlan_info(kMinVlan, BRIDGE_VLAN_INFO_RANGE_BEGIN),
        vlan_info(kMaxVlan, BRIDGE_VLAN_INFO_RANGE_END),
    };
    if (Status s = vlan_request(nl_, RTM_DELLINK, port, all, what + ": clear"); !s.ok()) return s;

    std::vector<bridge_vlan_info> want;
    if (cfg.mode == VlanConfig::Mode::kAccess) {
        // pvid: untagged frames from the node join this VLAN;
        // untagged: frames of this VLAN leave toward the node without a tag.
        want.push_back(
            vlan_info(cfg.access_vlan, BRIDGE_VLAN_INFO_PVID | BRIDGE_VLAN_INFO_UNTAGGED));
    } else {
        for (const auto v : cfg.trunk_vlans) want.push_back(vlan_info(v, 0));  // tagged
    }
    return vlan_request(nl_, RTM_SETLINK, port, want, what);
}

}  // namespace ranlab::netfab

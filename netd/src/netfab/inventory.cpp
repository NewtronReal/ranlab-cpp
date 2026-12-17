#include "netfab/inventory.hpp"

#include <linux/if_bridge.h>
#include <linux/if_link.h>
#include <linux/rtnetlink.h>
#include <net/if.h>
#include <sys/socket.h>

#include <algorithm>
#include <cerrno>
#include <cstring>

#include "netlink/attr.hpp"

namespace ranlab::netfab {
namespace {

// Splits one RTM_NEWLINK reply into its ifinfomsg and attributes.
bool decode(const std::uint8_t* msg, std::size_t len, ifinfomsg& ifi,
            std::vector<netlink::Attr>& attrs) {
    const std::size_t head = netlink::align4(sizeof(nlmsghdr));
    if (len < head + sizeof(ifinfomsg)) return false;
    nlmsghdr h{};
    std::memcpy(&h, msg, sizeof h);
    if (h.nlmsg_type != RTM_NEWLINK) return false;
    std::memcpy(&ifi, msg + head, sizeof ifi);
    const std::size_t body = head + netlink::align4(sizeof(ifinfomsg));
    attrs = netlink::parse_attrs(msg + body, len - body);
    return true;
}

}  // namespace

Result<std::vector<LinkInfo>> list_links(netlink::Socket& nl) {
    netlink::Message m(RTM_GETLINK, NLM_F_REQUEST);
    ifinfomsg req{};
    req.ifi_family = AF_UNSPEC;
    m.put_header(req);
    std::vector<LinkInfo> links;
    const Status s = nl.dump(m, "list links", [&](const std::uint8_t* msg, std::size_t len) {
        ifinfomsg ifi{};
        std::vector<netlink::Attr> attrs;
        if (!decode(msg, len, ifi, attrs)) return;
        LinkInfo l;
        l.index = ifi.ifi_index;
        l.up = (ifi.ifi_flags & static_cast<unsigned>(IFF_UP)) != 0;
        if (const auto* a = netlink::find_attr(attrs, IFLA_IFNAME)) l.name = a->str();
        if (const auto* a = netlink::find_attr(attrs, IFLA_IFALIAS)) l.alias = a->str();
        if (const auto* a = netlink::find_attr(attrs, IFLA_MASTER)) {
            l.master = static_cast<int>(a->u32());
        }
        if (const auto* a = netlink::find_attr(attrs, IFLA_MTU)) l.mtu = a->u32();
        if (const auto* a = netlink::find_attr(attrs, IFLA_LINKINFO)) {
            const auto info = a->nested();
            if (const auto* k = netlink::find_attr(info, IFLA_INFO_KIND)) l.kind = k->str();
        }
        links.push_back(std::move(l));
    });
    if (!s.ok()) return s;
    return links;
}

Result<LinkInfo> get_link(netlink::Socket& nl, const std::string& name) {
    auto all = list_links(nl);
    if (!all.ok()) return all.status();
    for (auto& l : all.value()) {
        if (l.name == name) return l;
    }
    return Status::error(ENODEV, "find link " + name);
}

Result<std::vector<VlanEntry>> port_vlans(netlink::Socket& nl, const std::string& port) {
    auto link = get_link(nl, port);
    if (!link.ok()) return link.status();
    const int index = link.value().index;

    netlink::Message m(RTM_GETLINK, NLM_F_REQUEST);
    ifinfomsg req{};
    req.ifi_family = AF_BRIDGE;
    m.put_header(req);
    m.put_u32(IFLA_EXT_MASK, RTEXT_FILTER_BRVLAN);  // include per-port VLAN lists
    std::vector<VlanEntry> vlans;
    const Status s =
        nl.dump(m, "read VLANs of " + port, [&](const std::uint8_t* msg, std::size_t len) {
            ifinfomsg ifi{};
            std::vector<netlink::Attr> attrs;
            if (!decode(msg, len, ifi, attrs) || ifi.ifi_index != index) return;
            const auto* spec = netlink::find_attr(attrs, IFLA_AF_SPEC);
            if (spec == nullptr) return;
            for (const auto& a : spec->nested()) {
                if (a.type != IFLA_BRIDGE_VLAN_INFO || a.len < sizeof(bridge_vlan_info)) continue;
                bridge_vlan_info v{};
                std::memcpy(&v, a.data, sizeof v);
                vlans.push_back({v.vid, (v.flags & BRIDGE_VLAN_INFO_PVID) != 0,
                                 (v.flags & BRIDGE_VLAN_INFO_UNTAGGED) != 0});
            }
        });
    if (!s.ok()) return s;
    std::sort(vlans.begin(), vlans.end(),
              [](const VlanEntry& a, const VlanEntry& b) { return a.vid < b.vid; });
    return vlans;
}

}  // namespace ranlab::netfab

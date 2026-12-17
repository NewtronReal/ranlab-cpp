#include "netfab/link.hpp"

#include <linux/if_link.h>
#include <linux/rtnetlink.h>
#include <net/if.h>
#include <sys/socket.h>

#include <cerrno>

#include "netfab/names.hpp"

namespace ranlab::netfab {
namespace {

constexpr std::uint16_t kRequestFlags = NLM_F_REQUEST | NLM_F_ACK;

Status refuse_unmanaged(const std::string& what, const std::string& name) {
    return Status::error(EPERM, what + " " + name, "netd only manages interfaces named rl*");
}

// A link message aimed at an existing interface, identified by name: index 0 plus
// IFLA_IFNAME. The kernel resolves the name in the socket's own namespace, so this
// works for sockets opened inside a node's namespace too.
netlink::Message link_message(std::uint16_t type, std::uint16_t flags, const std::string& name) {
    netlink::Message m(type, flags);
    ifinfomsg ifi{};
    ifi.ifi_family = AF_UNSPEC;
    m.put_header(ifi);
    m.put_string(IFLA_IFNAME, name);
    return m;
}

}  // namespace

Result<int> link_index(const std::string& name) {
    const unsigned idx = ::if_nametoindex(name.c_str());
    if (idx == 0) return Status::error(errno == 0 ? ENODEV : errno, "find link " + name);
    return static_cast<int>(idx);
}

Status create_bridge(netlink::Socket& nl, const std::string& name) {
    const std::string what = "create bridge " + name;
    if (!is_managed_name(name)) return refuse_unmanaged("create bridge", name);

    // NLM_F_CREATE | NLM_F_EXCL: create, and fail if it already exists.
    auto m = link_message(RTM_NEWLINK, kRequestFlags | NLM_F_CREATE | NLM_F_EXCL, name);
    // IFLA_LINKINFO { IFLA_INFO_KIND "bridge", IFLA_INFO_DATA { IFLA_BR_VLAN_FILTERING 1 } }
    const auto linkinfo = m.begin_nested(IFLA_LINKINFO);
    m.put_string(IFLA_INFO_KIND, "bridge");
    const auto data = m.begin_nested(IFLA_INFO_DATA);
    m.put_u8(IFLA_BR_VLAN_FILTERING, 1);
    // New ports join no VLAN by default (instead of VLAN 1 untagged), so a port
    // carries nothing until netd says which VLANs it belongs to.
    m.put_u16(IFLA_BR_VLAN_DEFAULT_PVID, 0);
    m.end_nested(data);
    m.end_nested(linkinfo);
    return nl.request(m, what);
}

Status ensure_bridge(netlink::Socket& nl, const std::string& name) {
    Status s = create_bridge(nl, name);
    if (s.code() == EEXIST) return Status();
    return s;
}

Status set_link_up(netlink::Socket& nl, const std::string& name, bool up) {
    if (!is_managed_name(name)) return refuse_unmanaged("set link", name);
    return detail::set_up_by_name(nl, name, up);
}

Status detail::set_up_by_name(netlink::Socket& nl, const std::string& name, bool up) {
    const std::string what = std::string("set link ") + name + (up ? " up" : " down");
    if (!is_valid_ifname(name)) return Status::error(EINVAL, what, "invalid interface name");
    netlink::Message m(RTM_NEWLINK, kRequestFlags);
    ifinfomsg ifi{};
    ifi.ifi_family = AF_UNSPEC;
    constexpr auto kUp = static_cast<unsigned>(IFF_UP);  // IFF_UP is an enum in <net/if.h>
    ifi.ifi_flags = up ? kUp : 0U;
    ifi.ifi_change = kUp;  // only the UP bit is being changed
    m.put_header(ifi);
    m.put_string(IFLA_IFNAME, name);
    return nl.request(m, what);
}

Status set_alias(netlink::Socket& nl, const std::string& name, const std::string& alias) {
    if (!is_managed_name(name)) return refuse_unmanaged("set alias on", name);
    auto m = link_message(RTM_NEWLINK, kRequestFlags, name);
    m.put_string(IFLA_IFALIAS, alias);
    return nl.request(m, "set alias on " + name);
}

Status delete_link(netlink::Socket& nl, const std::string& name) {
    if (!is_managed_name(name)) return refuse_unmanaged("delete link", name);
    auto m = link_message(RTM_DELLINK, kRequestFlags, name);
    Status s = nl.request(m, "delete link " + name);
    if (s.code() == ENODEV) return Status();  // already gone: deleting is idempotent
    return s;
}

}  // namespace ranlab::netfab

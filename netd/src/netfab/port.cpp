#include "netfab/port.hpp"

#include <linux/if_link.h>
#include <linux/rtnetlink.h>
#include <linux/veth.h>
#include <sys/socket.h>

#include <cerrno>

#include "netfab/link.hpp"
#include "netfab/names.hpp"

namespace ranlab::netfab {

Status create_port(netlink::Socket& host_nl, const Netns& node_ns, const PortSpec& spec) {
    const std::string what = "create port " + spec.host_name + " <-> " + spec.node_ifname;
    if (!is_managed_name(spec.host_name)) {
        return Status::error(EPERM, what, "host end must be named rl*");
    }
    if (!is_valid_ifname(spec.node_ifname)) {
        return Status::error(EINVAL, what, "invalid node interface name");
    }
    if (spec.mtu < 68 || spec.mtu > 65535) return Status::error(EINVAL, what, "MTU out of range");

    // ip link add HOST mtu M type veth peer name NODEIF mtu M netns FD
    netlink::Message m(RTM_NEWLINK, NLM_F_REQUEST | NLM_F_ACK | NLM_F_CREATE | NLM_F_EXCL);
    ifinfomsg ifi{};
    ifi.ifi_family = AF_UNSPEC;
    m.put_header(ifi);
    m.put_string(IFLA_IFNAME, spec.host_name);
    m.put_u32(IFLA_MTU, spec.mtu);
    const auto linkinfo = m.begin_nested(IFLA_LINKINFO);
    m.put_string(IFLA_INFO_KIND, "veth");
    const auto data = m.begin_nested(IFLA_INFO_DATA);
    // VETH_INFO_PEER: an ifinfomsg for the peer, then the peer's own attributes.
    const auto peer = m.begin_nested(VETH_INFO_PEER, /*flag=*/false);
    ifinfomsg peer_ifi{};
    peer_ifi.ifi_family = AF_UNSPEC;
    m.put_header(peer_ifi);
    m.put_string(IFLA_IFNAME, spec.node_ifname);
    m.put_u32(IFLA_MTU, spec.mtu);
    m.put_u32(IFLA_NET_NS_FD, static_cast<std::uint32_t>(node_ns.fd()));
    m.end_nested(peer);
    m.end_nested(data);
    m.end_nested(linkinfo);
    if (Status s = host_nl.request(m, what); !s.ok()) return s;

    // From here on, undo the veth if a later step fails, so no half-made port remains.
    auto fail = [&](Status s) {
        delete_port(host_nl, spec.host_name);
        return s;
    };
    if (!spec.alias.empty()) {
        if (Status s = set_alias(host_nl, spec.host_name, spec.alias); !s.ok()) return fail(s);
    }
    if (Status s = set_link_up(host_nl, spec.host_name, true); !s.ok()) return fail(s);
    if (Status s = set_node_link_up(node_ns, spec.node_ifname, true); !s.ok()) return fail(s);
    return Status();
}

Status delete_port(netlink::Socket& host_nl, const std::string& host_name) {
    return delete_link(host_nl, host_name);
}

Status set_node_link_up(const Netns& node_ns, const std::string& ifname, bool up) {
    auto nl = open_socket_in(node_ns);
    if (!nl.ok()) return nl.status();
    return detail::set_up_by_name(nl.value(), ifname, up);
}

}  // namespace ranlab::netfab

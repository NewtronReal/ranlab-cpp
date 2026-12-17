// Reading state back: link dumps and bridge-port VLAN dumps.
#include <gtest/gtest.h>

#include <memory>
#include <string>

#include "netfab/inventory.hpp"
#include "netfab/link.hpp"
#include "netfab/names.hpp"
#include "netfab/netns.hpp"
#include "netfab/port.hpp"
#include "netfab/switch_driver.hpp"
#include "netlink/socket.hpp"
#include "testutil.hpp"

namespace ranlab::netfab {
namespace {

using testutil::FakeNode;
using testutil::sh;

class Inventory : public ::testing::Test {
  protected:
    void SetUp() override {
        auto s = netlink::Socket::open();
        ASSERT_TRUE(s.ok()) << s.status().message();
        nl_ = std::make_unique<netlink::Socket>(std::move(s).value());
    }
    std::unique_ptr<netlink::Socket> nl_;
};

TEST_F(Inventory, ListsLoopbackInAFreshNamespace) {
    auto links = list_links(*nl_);
    ASSERT_TRUE(links.ok()) << links.status().message();
    ASSERT_EQ(links.value().size(), 1U);  // a new netns contains only lo
    EXPECT_EQ(links.value()[0].name, "lo");
    EXPECT_EQ(links.value()[0].kind, "");
}

TEST_F(Inventory, SeesBridgePortWithAliasKindMasterAndMtu) {
    FakeNode node;
    auto ns = Netns::from_pid(node.pid());
    ASSERT_TRUE(ns.ok());
    LinuxBridgeDriver drv(*nl_);
    const std::string br = bridge_name("inv", "sw0");
    ASSERT_TRUE(drv.ensure_switch(br, bridge_alias("inv", "sw0")).ok());
    const std::string port = port_name("inv", "n1", "fh0");
    ASSERT_TRUE(
        create_port(*nl_, ns.value(), {port, "fh0", 9000, port_alias("inv", "n1", "fh0")}).ok());
    ASSERT_TRUE(drv.attach_port(br, port).ok());

    auto b = get_link(*nl_, br);
    auto p = get_link(*nl_, port);
    ASSERT_TRUE(b.ok() && p.ok());
    EXPECT_EQ(b.value().kind, "bridge");
    EXPECT_EQ(b.value().alias, "ranlab:inv/sw0");
    EXPECT_TRUE(b.value().up);
    EXPECT_EQ(p.value().kind, "veth");
    EXPECT_EQ(p.value().alias, "ranlab:inv/n1/fh0");
    EXPECT_EQ(p.value().master, b.value().index);
    EXPECT_EQ(p.value().mtu, 9000U);
    EXPECT_EQ(get_link(*nl_, "rlnothere").status().code(), ENODEV);

    // VLANs read back exactly as written (and nothing before: default_pvid 0).
    auto none = port_vlans(*nl_, port);
    ASSERT_TRUE(none.ok()) << none.status().message();
    EXPECT_TRUE(none.value().empty());
    ASSERT_TRUE(drv.set_port_vlans(port, VlanConfig::trunk({300, 100})).ok());
    auto trunk = port_vlans(*nl_, port);
    ASSERT_TRUE(trunk.ok());
    ASSERT_EQ(trunk.value().size(), 2U);
    EXPECT_EQ(trunk.value()[0], (VlanEntry{100, false, false}));
    EXPECT_EQ(trunk.value()[1], (VlanEntry{300, false, false}));
    ASSERT_TRUE(drv.set_port_vlans(port, VlanConfig::access(42)).ok());
    auto access = port_vlans(*nl_, port);
    ASSERT_TRUE(access.ok());
    ASSERT_EQ(access.value().size(), 1U);
    EXPECT_EQ(access.value()[0], (VlanEntry{42, true, true}));

    delete_port(*nl_, port);
    drv.delete_switch(br);
}

TEST_F(Inventory, DumpHandlesManyLinksAcrossDatagrams) {
    // ~300 links do not fit in one dump datagram, so this exercises the
    // multi-part path that ends with NLMSG_DONE.
    sh("for i in $(seq 1 300); do echo \"link add rlmany$i type dummy\"; done | ip -batch -");
    auto links = list_links(*nl_);
    ASSERT_TRUE(links.ok()) << links.status().message();
    int many = 0;
    for (const auto& l : links.value()) many += l.name.rfind("rlmany", 0) == 0 ? 1 : 0;
    EXPECT_EQ(many, 300);
    sh("for i in $(seq 1 300); do echo \"link del rlmany$i\"; done | ip -batch -");
}

}  // namespace
}  // namespace ranlab::netfab

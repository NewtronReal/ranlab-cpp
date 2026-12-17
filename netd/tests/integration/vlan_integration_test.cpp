// The Phase 6 lab, built by netd's own code: four fake nodes on one bridge.
//
//   a  access 100   b  access 100   c  access 200   d  trunk 100,200
//
// Expected: a<->b ok, a->c blocked, d reaches a on VLAN 100 and c on VLAN 200.
//
// c also has an address in a's subnet (10.0.100.3). Without that, "a cannot reach
// c" would pass even with VLANs broken, simply because there is no route between
// 10.0.100.0/24 and 10.0.200.0/24. Same subnet means only the VLAN can block it.
#include <gtest/gtest.h>

#include <map>
#include <memory>
#include <string>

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

bool pings(const FakeNode& from, const std::string& ip) {
    // Clear earlier ARP state: after a blocked ping the entry stays INCOMPLETE and is
    // retried only once a second, which can outlast a 1 s ping (see Phase 12 guide).
    from.exec("ip neigh flush to " + ip);
    return from.exec("ping -c1 -W1 " + ip).find("1 received") != std::string::npos;
}

class VlanLab : public ::testing::Test {
  protected:
    void SetUp() override {
        auto s = netlink::Socket::open();
        ASSERT_TRUE(s.ok()) << s.status().message();
        nl_ = std::make_unique<netlink::Socket>(std::move(s).value());
        driver_ = std::make_unique<LinuxBridgeDriver>(*nl_);
        ASSERT_TRUE(driver_->ensure_switch(br_, bridge_alias("vlanlab", "sw0")).ok());
    }
    void TearDown() override {
        for (const auto& [name, port] : ports_) delete_port(*nl_, port);
        driver_->delete_switch(br_);
    }

    // Wires node `n`'s eth1 to the bridge with the given VLAN config.
    void wire(const std::string& n, const VlanConfig& cfg) {
        auto ns = Netns::from_pid(nodes_[n].pid());
        ASSERT_TRUE(ns.ok()) << ns.status().message();
        const std::string port = port_name("vlanlab", n, "eth1");
        ports_[n] = port;
        Status s = create_port(*nl_, ns.value(), {port, "eth1", 1500, ""});
        ASSERT_TRUE(s.ok()) << s.message();
        s = driver_->attach_port(br_, port);
        ASSERT_TRUE(s.ok()) << s.message();
        s = driver_->set_port_vlans(port, cfg);
        ASSERT_TRUE(s.ok()) << s.message();
    }

    const std::string br_ = bridge_name("vlanlab", "sw0");
    std::unique_ptr<netlink::Socket> nl_;
    std::unique_ptr<LinuxBridgeDriver> driver_;
    std::map<std::string, FakeNode> nodes_{};  // default-constructed on first use
    std::map<std::string, std::string> ports_;
};

TEST_F(VlanLab, AccessAndTrunkPortsIsolateVlans) {
    wire("a", VlanConfig::access(100));
    wire("b", VlanConfig::access(100));
    wire("c", VlanConfig::access(200));
    wire("d", VlanConfig::trunk({100, 200}));

    nodes_["a"].exec("ip addr add 10.0.100.1/24 dev eth1");
    nodes_["b"].exec("ip addr add 10.0.100.2/24 dev eth1");
    nodes_["c"].exec("ip addr add 10.0.200.3/24 dev eth1");
    nodes_["c"].exec("ip addr add 10.0.100.3/24 dev eth1");  // same subnet as a, other VLAN
    // The trunk node creates its own 802.1Q sub-interfaces, as a real node would.
    nodes_["d"].exec("ip link add link eth1 name eth1.100 type vlan id 100");
    nodes_["d"].exec("ip link add link eth1 name eth1.200 type vlan id 200");
    nodes_["d"].exec("ip link set eth1.100 up");
    nodes_["d"].exec("ip link set eth1.200 up");
    nodes_["d"].exec("ip addr add 10.0.100.4/24 dev eth1.100");
    nodes_["d"].exec("ip addr add 10.0.200.4/24 dev eth1.200");

    const std::string table = sh("bridge vlan show");
    SCOPED_TRACE(table);  // printed if any expectation below fails
    EXPECT_TRUE(pings(nodes_["a"], "10.0.100.2")) << "same VLAN must work";
    EXPECT_FALSE(pings(nodes_["a"], "10.0.100.3")) << "VLAN 100 must not reach VLAN 200";
    EXPECT_TRUE(pings(nodes_["d"], "10.0.100.1")) << "trunk to access on 100";
    EXPECT_TRUE(pings(nodes_["d"], "10.0.200.3")) << "trunk to access on 200";

    // Control: move c to VLAN 100, live. Now a must reach it, which proves the
    // failure above came from VLAN isolation and nothing else.
    ASSERT_TRUE(driver_->set_port_vlans(ports_["c"], VlanConfig::access(100)).ok());
    EXPECT_TRUE(pings(nodes_["a"], "10.0.100.3")) << "after moving c to VLAN 100";
}

TEST_F(VlanLab, NewPortsCarryNoVlanUntilConfigured) {
    auto ns = Netns::from_pid(nodes_["a"].pid());
    ASSERT_TRUE(ns.ok());
    const std::string port = port_name("vlanlab", "a", "eth1");
    ports_["a"] = port;
    ASSERT_TRUE(create_port(*nl_, ns.value(), {port, "eth1", 1500, ""}).ok());
    ASSERT_TRUE(driver_->attach_port(br_, port).ok());
    // default_pvid 0 on the bridge: the port joined no VLAN.
    const std::string vlans = sh("bridge vlan show dev " + port);
    EXPECT_EQ(vlans.find(" 1 "), std::string::npos) << vlans;
    ASSERT_TRUE(driver_->set_port_vlans(port, VlanConfig::access(300)).ok());
    EXPECT_NE(sh("bridge vlan show dev " + port).find("300 PVID Egress Untagged"),
              std::string::npos);
    // Replacing the config removes the old VLAN.
    ASSERT_TRUE(driver_->set_port_vlans(port, VlanConfig::trunk({10, 20})).ok());
    const std::string after = sh("bridge vlan show dev " + port);
    EXPECT_EQ(after.find("300"), std::string::npos) << after;
    EXPECT_NE(after.find("10"), std::string::npos) << after;
    EXPECT_NE(after.find("20"), std::string::npos) << after;
}

TEST(VlanConfigValidate, RejectsBadConfigs) {
    EXPECT_TRUE(validate(VlanConfig::access(1)).ok());
    EXPECT_TRUE(validate(VlanConfig::trunk({1, 4094})).ok());
    EXPECT_FALSE(validate(VlanConfig::access(0)).ok());
    EXPECT_FALSE(validate(VlanConfig::access(4095)).ok());
    EXPECT_FALSE(validate(VlanConfig::trunk({})).ok());
    EXPECT_FALSE(validate(VlanConfig::trunk({100, 100})).ok());
}

}  // namespace
}  // namespace ranlab::netfab

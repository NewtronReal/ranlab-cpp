// The Phase 28 gate at the netd level: the requests PATCH /links/{link} sends
// (ensure_port, ensure_impairment), against two live nodes. Ping must break and
// recover each time, and the node's interface must be the same one throughout:
// the port changes in place, the node is never restarted or rewired.
#include <gtest/gtest.h>

#include <string>

#include "netlink/socket.hpp"
#include "server/handlers.hpp"
#include "testutil.hpp"

namespace ranlab::netd {
namespace {

using nlohmann::json;
using testutil::FakeNode;

bool pings(const FakeNode& from, const std::string& ip) {
    from.exec("ip neigh flush to " + ip);  // see vlan_integration_test.cpp
    return from.exec("ping -c1 -W1 " + ip).find("1 received") != std::string::npos;
}

class Runtime : public ::testing::Test {
  protected:
    void SetUp() override {
        auto s = netlink::Socket::open();
        ASSERT_TRUE(s.ok()) << s.status().message();
        nl_ = std::make_unique<netlink::Socket>(std::move(s).value());
        ctx_ = std::make_unique<Context>(*nl_);
        ok("ensure_switch", {{"lab", "rt"}, {"switch", "sw0"}});
        port(a_, "a", json::object());
        port(b_, "b", json::object());
        a_.exec("ip addr add 10.28.0.1/24 dev eth1");
        b_.exec("ip addr add 10.28.0.2/24 dev eth1");
    }
    void TearDown() override { call("teardown", {{"lab", "rt"}}); }

    json call(const std::string& op, const json& args) {
        return handle_request({{"id", 1}, {"op", op}, {"args", args}}, *ctx_);
    }
    json ok(const std::string& op, const json& args) {
        const json r = call(op, args);
        EXPECT_TRUE(r.value("ok", false)) << op << " " << r.dump();
        return r.value("result", json::object());
    }
    // ensure_port for node `n`'s eth1: access VLAN 100 and up unless `change` says otherwise.
    json port(const FakeNode& node, const std::string& n, const json& change) {
        json args = {{"lab", "rt"},       {"node", n},        {"iface", "eth1"}, {"switch", "sw0"},
                     {"pid", node.pid()}, {"mode", "access"}, {"vlan", 100},     {"state", "up"}};
        args.update(change);
        return ok("ensure_port", args);
    }
    json impair(const json& settings) {
        json args = {{"lab", "rt"}, {"node", "b"}, {"iface", "eth1"}};
        args.update(settings);
        return ok("ensure_impairment", args);
    }
    std::string b_ifindex() { return b_.exec("cat /sys/class/net/eth1/ifindex"); }

    FakeNode a_, b_;
    std::unique_ptr<netlink::Socket> nl_;
    std::unique_ptr<Context> ctx_;
};

TEST_F(Runtime, PingBreaksAndRecoversWithoutRewiringTheNode) {
    const std::string ifindex = b_ifindex();
    ASSERT_TRUE(pings(a_, "10.28.0.2")) << "same VLAN, both up";

    EXPECT_TRUE(port(b_, "b", {{"state", "down"}})["changed"]);
    EXPECT_FALSE(pings(a_, "10.28.0.2")) << "b's port down";
    EXPECT_TRUE(port(b_, "b", json::object())["changed"]);
    EXPECT_TRUE(pings(a_, "10.28.0.2")) << "b's port up again";

    EXPECT_TRUE(port(b_, "b", {{"vlan", 200}})["changed"]);
    EXPECT_FALSE(pings(a_, "10.28.0.2")) << "b moved to VLAN 200";
    EXPECT_TRUE(port(b_, "b", json::object())["changed"]);
    EXPECT_TRUE(pings(a_, "10.28.0.2")) << "b back on VLAN 100";

    EXPECT_TRUE(impair({{"loss_pct", 100}})["changed"]);
    EXPECT_FALSE(pings(a_, "10.28.0.2")) << "every frame towards b dropped";
    EXPECT_TRUE(impair(json::object())["changed"]);
    EXPECT_TRUE(pings(a_, "10.28.0.2")) << "impairment removed";

    EXPECT_FALSE(port(b_, "b", json::object())["changed"]) << "already as asked: nothing to do";
    EXPECT_EQ(b_ifindex(), ifindex) << "b's eth1 must be the same interface throughout";
}

}  // namespace
}  // namespace ranlab::netd

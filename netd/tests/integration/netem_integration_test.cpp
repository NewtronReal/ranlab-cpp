// tc netem through netd's own netlink code, checked three ways: read back by
// netd, read by `tc -j` (an independent decoder of the same kernel state), and by
// its effect on a ping through the port.
#include <gtest/gtest.h>

#include <memory>
#include <regex>
#include <string>

#include "netfab/inventory.hpp"
#include "netfab/names.hpp"
#include "netfab/netem.hpp"
#include "netfab/netns.hpp"
#include "netfab/port.hpp"
#include "netlink/socket.hpp"
#include "server/handlers.hpp"
#include "testutil.hpp"

namespace ranlab::netfab {
namespace {

using testutil::FakeNode;
using testutil::sh;

class NetemTest : public ::testing::Test {
  protected:
    void SetUp() override {
        auto s = netlink::Socket::open();
        ASSERT_TRUE(s.ok()) << s.status().message();
        nl_ = std::make_unique<netlink::Socket>(std::move(s).value());
        auto ns = Netns::from_pid(node_.pid());
        ASSERT_TRUE(ns.ok()) << ns.status().message();
        ASSERT_TRUE(create_port(*nl_, ns.value(), {port_, "eth1", 1500, ""}).ok());
        auto link = get_link(*nl_, port_);
        ASSERT_TRUE(link.ok());
        index_ = link.value().index;
    }
    void TearDown() override { delete_port(*nl_, port_); }

    std::optional<Netem> current() {
        auto r = read_netem(*nl_, index_);
        EXPECT_TRUE(r.ok()) << r.status().message();
        return r.ok() ? r.value() : std::nullopt;
    }
    std::string tc() { return sh("tc -j qdisc show dev " + port_); }

    // Round-trip time in ms of one ping from netd's namespace to the node.
    double rtt_ms() {
        const std::string out = sh("ping -c1 -W2 10.77.0.2");
        std::smatch m;
        if (!std::regex_search(out, m, std::regex(R"(time=([0-9.]+) ms)"))) return -1;
        return std::stod(m[1]);
    }

    FakeNode node_;
    std::unique_ptr<netlink::Socket> nl_;
    std::string port_ = "rlnetemtest0";
    int index_ = 0;
};

TEST_F(NetemTest, UnitsAreTheKernels) {
    const Netem n = netem_from(5000, 1000, 1.0, 100.0);
    EXPECT_EQ(n.delay_ns, 5'000'000U);
    EXPECT_EQ(n.jitter_ns, 1'000'000U);
    EXPECT_EQ(n.loss, 42949673U);  // 1% of UINT32_MAX, rounded, as tc computes it
    EXPECT_EQ(n.rate_bytes, 12'500'000U);
    EXPECT_EQ(netem_from(0, 0, 100.0, 0).loss, 0xFFFFFFFFU);
    EXPECT_TRUE(netem_from(0, 0, 0, 0).empty());
}

TEST_F(NetemTest, SetReadReplaceAndClear) {
    EXPECT_EQ(current(), std::nullopt);  // a fresh veth has no netem

    const Netem full = netem_from(5000, 1000, 1.0, 100.0);
    ASSERT_TRUE(set_netem(*nl_, index_, full).ok());
    EXPECT_EQ(current(), full);
    const std::string j = tc();
    EXPECT_NE(j.find(R"("kind":"netem")"), std::string::npos) << j;
    EXPECT_NE(j.find(R"("delay":0.005)"), std::string::npos) << j;
    EXPECT_NE(j.find(R"("jitter":0.001)"), std::string::npos) << j;
    EXPECT_NE(j.find(R"("loss":0.01)"), std::string::npos) << j;
    EXPECT_NE(j.find(R"("rate":12500000)"), std::string::npos) << j;

    // Replace, not add: fields left out go back to none.
    const Netem delay_only = netem_from(20000, 0, 0, 0);
    ASSERT_TRUE(set_netem(*nl_, index_, delay_only).ok());
    EXPECT_EQ(current(), delay_only);
    EXPECT_EQ(tc().find("loss"), std::string::npos) << tc();

    ASSERT_TRUE(clear_root_qdisc(*nl_, index_).ok());
    EXPECT_EQ(current(), std::nullopt);
    EXPECT_EQ(tc().find("netem"), std::string::npos) << tc();
    EXPECT_TRUE(clear_root_qdisc(*nl_, index_).ok());  // nothing to clear: still fine

    const Status empty = set_netem(*nl_, index_, Netem{});
    EXPECT_EQ(empty.code(), EINVAL) << empty.message();
}

TEST_F(NetemTest, DelayShowsUpInTheRoundTrip) {
    sh("ip addr add 10.77.0.1/24 dev " + port_);
    node_.exec("ip addr add 10.77.0.2/24 dev eth1");
    const double before = rtt_ms();
    ASSERT_GE(before, 0) << "no ping through the port";
    ASSERT_LT(before, 15);
    // Egress of the host end: the echo request is delayed on its way to the node.
    ASSERT_TRUE(set_netem(*nl_, index_, netem_from(30000, 0, 0, 0)).ok());
    EXPECT_GE(rtt_ms(), 30.0);
    ASSERT_TRUE(clear_root_qdisc(*nl_, index_).ok());
    EXPECT_LT(rtt_ms(), 15.0);
}

// The op: exact settings, read back first (changed only when different), all-zero
// removes, and only ports netd made can be named.
TEST(EnsureImpairment, IdempotentExactAndRemovable) {
    using nlohmann::json;
    auto s = netlink::Socket::open();
    ASSERT_TRUE(s.ok());
    netlink::Socket nl = std::move(s).value();
    netd::Context ctx(nl);
    FakeNode node;
    auto ns = Netns::from_pid(node.pid());
    ASSERT_TRUE(ns.ok());
    const std::string port = port_name("imp", "ru1", "fh0");
    ASSERT_TRUE(
        create_port(nl, ns.value(), {port, "fh0", 1500, port_alias("imp", "ru1", "fh0")}).ok());
    auto call = [&](json args) {
        args["lab"] = "imp";
        args["node"] = "ru1";
        args["iface"] = "fh0";
        return netd::handle_request({{"id", 1}, {"op", "ensure_impairment"}, {"args", args}}, ctx);
    };
    auto changed = [&](const json& args) {
        const json r = call(args);
        EXPECT_TRUE(r.value("ok", false)) << r.dump();
        EXPECT_EQ(r["result"]["name"], port);
        return r["result"]["changed"].get<bool>();
    };

    EXPECT_FALSE(changed(json::object()));  // nothing asked, nothing there
    EXPECT_TRUE(changed({{"delay_us", 50}, {"jitter_us", 5}}));
    EXPECT_FALSE(changed({{"delay_us", 50}, {"jitter_us", 5}}));  // read back: same
    EXPECT_NE(sh("tc -j qdisc show dev " + port).find(R"("delay":5e-05)"), std::string::npos)
        << sh("tc -j qdisc show dev " + port);
    EXPECT_TRUE(changed({{"delay_us", 50}, {"jitter_us", 5}, {"loss_pct", 0.5}}));
    EXPECT_TRUE(changed({{"rate_mbit", 10}}));  // exactly this: the delay is gone
    auto idx = get_link(nl, port);
    ASSERT_TRUE(idx.ok());
    auto now = read_netem(nl, idx.value().index);
    ASSERT_TRUE(now.ok() && now.value().has_value());
    EXPECT_EQ(*now.value(), netem_from(0, 0, 0, 10));
    EXPECT_TRUE(changed({{"delay_us", 0}, {"loss_pct", 0}}));  // all zero: removed
    EXPECT_EQ(sh("tc -j qdisc show dev " + port).find("netem"), std::string::npos);
    EXPECT_FALSE(changed(json::object()));

    const json missing = netd::handle_request(
        {{"id", 2},
         {"op", "ensure_impairment"},
         {"args", {{"lab", "imp"}, {"node", "nope"}, {"iface", "fh0"}, {"delay_us", 1}}}},
        ctx);
    EXPECT_EQ(missing["error"]["code"], "ENOENT") << missing.dump();
    delete_port(nl, port);
}

}  // namespace
}  // namespace ranlab::netfab

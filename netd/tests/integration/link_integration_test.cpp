// Integration tests against the real kernel.
//
// CTest runs this binary inside `unshare --user --map-root-user --net`, so it has
// CAP_NET_ADMIN over a private, empty network namespace and needs no root. The
// `ip` tool is used only to observe results independently of our own code.
#include <gtest/gtest.h>
#include <linux/if_link.h>
#include <linux/rtnetlink.h>

#include <array>
#include <cerrno>
#include <cstdio>
#include <memory>
#include <string>

#include "netfab/link.hpp"
#include "netfab/names.hpp"
#include "netlink/socket.hpp"

namespace ranlab::netfab {
namespace {

std::string sh(const std::string& cmd) {
    std::array<char, 4096> buf{};
    std::string out;
    const std::unique_ptr<FILE, int (*)(FILE*)> p(::popen((cmd + " 2>&1").c_str(), "r"), ::pclose);
    if (!p) return out;
    while (std::fgets(buf.data(), static_cast<int>(buf.size()), p.get()) != nullptr) {
        out += buf.data();
    }
    return out;
}

class LinkTest : public ::testing::Test {
  protected:
    void SetUp() override {
        auto s = netlink::Socket::open();
        ASSERT_TRUE(s.ok()) << s.status().message();
        nl_ = std::make_unique<netlink::Socket>(std::move(s).value());
    }
    std::unique_ptr<netlink::Socket> nl_;
};

TEST_F(LinkTest, CreateBridgeWithVlanFiltering) {
    const std::string br = bridge_name("lab", "sw0");
    ASSERT_TRUE(create_bridge(*nl_, br).ok());
    const std::string details = sh("ip -d link show " + br);
    EXPECT_NE(details.find("bridge"), std::string::npos) << details;
    EXPECT_NE(details.find("vlan_filtering 1"), std::string::npos) << details;
    ASSERT_TRUE(delete_link(*nl_, br).ok());
}

TEST_F(LinkTest, CreateTwiceFailsWithEexistAndKernelText) {
    const std::string br = "rlbr-twice";
    ASSERT_TRUE(create_bridge(*nl_, br).ok());
    const Status again = create_bridge(*nl_, br);
    EXPECT_EQ(again.code(), EEXIST);
    EXPECT_NE(again.message().find(br), std::string::npos) << again.message();
    EXPECT_TRUE(ensure_bridge(*nl_, br).ok());  // idempotent variant
    EXPECT_TRUE(delete_link(*nl_, br).ok());
}

TEST_F(LinkTest, UpDownAndAlias) {
    const std::string br = "rlbr-updown";
    ASSERT_TRUE(create_bridge(*nl_, br).ok());
    ASSERT_TRUE(set_link_up(*nl_, br, true).ok());
    EXPECT_NE(sh("ip link show " + br).find(",UP"), std::string::npos);
    ASSERT_TRUE(set_alias(*nl_, br, bridge_alias("lab", "sw0")).ok());
    EXPECT_NE(sh("ip link show " + br).find("alias ranlab:lab/sw0"), std::string::npos);
    ASSERT_TRUE(set_link_up(*nl_, br, false).ok());
    EXPECT_EQ(sh("ip link show " + br).find(",UP"), std::string::npos);
    EXPECT_TRUE(delete_link(*nl_, br).ok());
}

TEST_F(LinkTest, DeleteIsIdempotent) { EXPECT_TRUE(delete_link(*nl_, "rlbr-nothere").ok()); }

TEST_F(LinkTest, RefusesUnmanagedNames) {
    const Status s = create_bridge(*nl_, "br0");
    EXPECT_EQ(s.code(), EPERM);
    EXPECT_EQ(delete_link(*nl_, "lo").code(), EPERM);
    EXPECT_NE(sh("ip link show lo").find("lo:"), std::string::npos);  // still there
}

TEST_F(LinkTest, KernelErrorTextIsReported) {
    // Ask for a link type that doesn't exist. The kernel answers EOPNOTSUPP with an
    // extended-ACK message; this checks that the text reaches our Status.
    netlink::Message m(RTM_NEWLINK, NLM_F_REQUEST | NLM_F_ACK | NLM_F_CREATE | NLM_F_EXCL);
    ifinfomsg ifi{};
    m.put_header(ifi);
    m.put_string(IFLA_IFNAME, "rlbogus");
    const auto linkinfo = m.begin_nested(IFLA_LINKINFO);
    m.put_string(IFLA_INFO_KIND, "rl-no-such-kind");
    m.end_nested(linkinfo);
    const Status s = nl_->request(m, "create rlbogus");
    EXPECT_EQ(s.code(), EOPNOTSUPP) << s.message();
    EXPECT_NE(s.message().find("Unknown device type"), std::string::npos) << s.message();
    std::printf("kernel said: %s\n", s.message().c_str());
}

}  // namespace
}  // namespace ranlab::netfab

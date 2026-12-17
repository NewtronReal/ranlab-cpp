// Port integration tests: a forked child process with its own network namespace
// plays the role of a container. We reach its namespace through /proc/<pid>/ns/net,
// exactly as netd will for a Docker container's PID.
#include <gtest/gtest.h>
#include <sched.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <array>
#include <cerrno>
#include <cstdio>
#include <memory>
#include <string>

#include "netfab/link.hpp"
#include "netfab/names.hpp"
#include "netfab/netns.hpp"
#include "netfab/port.hpp"
#include "netlink/socket.hpp"
#include "testutil.hpp"

namespace ranlab::netfab {
namespace {

using testutil::FakeNode;
using testutil::sh;

class PortTest : public ::testing::Test {
  protected:
    void SetUp() override {
        ASSERT_GT(node_.pid(), 0) << "could not start a process in a new network namespace";
        auto s = netlink::Socket::open();
        ASSERT_TRUE(s.ok()) << s.status().message();
        nl_ = std::make_unique<netlink::Socket>(std::move(s).value());
        auto ns = Netns::from_pid(node_.pid());
        ASSERT_TRUE(ns.ok()) << ns.status().message();
        ns_ = std::make_unique<Netns>(std::move(ns).value());
    }
    FakeNode node_;
    std::unique_ptr<netlink::Socket> nl_;
    std::unique_ptr<Netns> ns_;
};

TEST_F(PortTest, CreatesVethIntoNodeWithNameMtuAndUp) {
    const PortSpec spec{port_name("lab", "ru1", "fh0"), "fh0", 9000,
                        port_alias("lab", "ru1", "fh0")};
    const Status s = create_port(*nl_, *ns_, spec);
    ASSERT_TRUE(s.ok()) << s.message();

    const std::string host = sh("ip -d link show " + spec.host_name);
    EXPECT_NE(host.find("veth"), std::string::npos) << host;
    EXPECT_NE(host.find("mtu 9000"), std::string::npos) << host;
    EXPECT_NE(host.find(",UP"), std::string::npos) << host;
    EXPECT_NE(host.find("alias ranlab:lab/ru1/fh0"), std::string::npos) << host;

    const std::string inside = node_.exec("ip link show fh0");
    EXPECT_NE(inside.find("fh0@"), std::string::npos) << inside;  // fh0@<peer>: a veth
    EXPECT_NE(inside.find("mtu 9000"), std::string::npos) << inside;
    EXPECT_NE(inside.find(",UP"), std::string::npos) << inside;
    // The node end never appeared on the host.
    EXPECT_NE(sh("ip link show fh0").find("does not exist"), std::string::npos);

    ASSERT_TRUE(delete_port(*nl_, spec.host_name).ok());
    EXPECT_NE(node_.exec("ip link show fh0").find("does not exist"), std::string::npos)
        << "deleting the host end must remove the peer";
    EXPECT_TRUE(delete_port(*nl_, spec.host_name).ok());  // idempotent
}

TEST_F(PortTest, TrafficFlowsThroughThePort) {
    const PortSpec spec{"rlporttest", "eth1", 1500, ""};
    ASSERT_TRUE(create_port(*nl_, *ns_, spec).ok());
    sh("ip addr add 10.99.0.1/24 dev rlporttest");
    node_.exec("ip addr add 10.99.0.2/24 dev eth1");
    const std::string ping = sh("ping -c1 -W1 10.99.0.2");
    EXPECT_NE(ping.find("1 received"), std::string::npos) << ping;
    EXPECT_TRUE(delete_port(*nl_, spec.host_name).ok());
}

TEST_F(PortTest, NameClashInsideNodeFailsAndLeavesNothingBehind) {
    node_.exec("ip link add fh0 type dummy");
    const PortSpec spec{"rlclash", "fh0", 1500, ""};
    const Status s = create_port(*nl_, *ns_, spec);
    EXPECT_EQ(s.code(), EEXIST) << s.message();
    EXPECT_NE(sh("ip link show rlclash").find("does not exist"), std::string::npos);
}

TEST_F(PortTest, RejectsBadSpecs) {
    EXPECT_EQ(create_port(*nl_, *ns_, {"eth9", "fh0", 1500, ""}).code(), EPERM);
    EXPECT_EQ(create_port(*nl_, *ns_, {"rlok", "bad/name", 1500, ""}).code(), EINVAL);
    EXPECT_EQ(create_port(*nl_, *ns_, {"rlok", "fh0", 10, ""}).code(), EINVAL);
}

TEST(Netns, FromPidRejectsNonsense) {
    EXPECT_FALSE(Netns::from_pid(0).ok());
    EXPECT_EQ(Netns::from_pid(999999999).status().code(), ENOENT);
}

}  // namespace
}  // namespace ranlab::netfab

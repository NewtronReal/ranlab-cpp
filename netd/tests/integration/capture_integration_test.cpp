// Capture on a real veth, inside the test's private user + network namespace.
#include <gtest/gtest.h>

#include <chrono>
#include <string>
#include <thread>

#include "capture/worker.hpp"
#include "testutil.hpp"

using ranlab::capture::Counters;
using ranlab::capture::Worker;
using ranlab::testutil::FakeNode;
using ranlab::testutil::sh;

namespace {

class Capture : public ::testing::Test {
  protected:
    void SetUp() override {
        ASSERT_TRUE(node.pid() > 0);
        const std::string pid = std::to_string(node.pid());
        // host end "rlcap0" here, node end "eth0" in the fake node, a VLAN 100 on both.
        ASSERT_EQ(sh("ip link add rlcap0 type veth peer name eth0 netns " + pid), "");
        // No IPv6 link-local addresses (a per-link setting, not a sysctl): without
        // them there is no neighbour discovery or MLD chatter, so every frame the
        // tests count is one they caused.
        sh("ip link set rlcap0 addrgenmode none");
        sh("ip addr add 10.9.0.1/24 dev rlcap0 && ip link set rlcap0 up");
        sh("ip link add link rlcap0 name rlcap0.100 type vlan id 100");
        sh("ip link set rlcap0.100 addrgenmode none");
        sh("ip addr add 10.9.100.1/24 dev rlcap0.100 && ip link set rlcap0.100 up");
        node.exec("ip link set eth0 addrgenmode none");
        node.exec("ip addr add 10.9.0.2/24 dev eth0");
        // One command per exec: "a && b" would run b on the host, not in the node
        // (the shell splits the line before nsenter ever sees it).
        node.exec("ip link set eth0 up");
        node.exec("ip link set lo up");
        node.exec("ip link add link eth0 name eth0.100 type vlan id 100");
        node.exec("ip link set eth0.100 addrgenmode none");
        node.exec("ip addr add 10.9.100.2/24 dev eth0.100");
        node.exec("ip link set eth0.100 up");
    }
    void TearDown() override { sh("ip link del rlcap0"); }

    // Waits until the counters satisfy `pred` (blocks are handed over within 100 ms).
    template <class Pred>
    Counters wait_for(const Worker& w, Pred pred) {
        Counters c;
        for (int i = 0; i < 50; ++i) {
            c = w.snapshot();
            if (pred(c)) break;
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
        }
        return c;
    }

    FakeNode node;
};

}  // namespace

TEST_F(Capture, CountsByDirectionVlanAndEtherType) {
    auto w = Worker::start("rlcap0");
    ASSERT_TRUE(w.ok()) << w.status().message();
    Worker& worker = *w.value();
    EXPECT_TRUE(worker.running());

    node.exec("ping -c 3 -i 0.2 -W 1 10.9.0.1");    // untagged
    node.exec("ping -c 2 -i 0.2 -W 1 10.9.100.1");  // VLAN 100

    const Counters c = wait_for(worker, [](const Counters& x) {
        return x.ethertypes.count(0x0800) != 0 && x.ethertypes.at(0x0800).packets >= 10;
    });
    // ping has exited, so every packet is in the ring; blocks are handed over
    // within 100 ms, but counting the last ones may lag that check by one block.
    // Echo requests come from the node, replies go to it.
    EXPECT_GE(c.from_node.packets, 5u);
    EXPECT_GE(c.to_node.packets, 5u);
    EXPECT_EQ(c.total.packets, c.from_node.packets + c.to_node.packets);
    ASSERT_TRUE(c.vlans.count(0));
    EXPECT_GE(c.vlans.at(0).packets, 6u);
    ASSERT_TRUE(c.vlans.count(100));
    EXPECT_GE(c.vlans.at(100).packets, 4u);
    ASSERT_TRUE(c.ethertypes.count(0x0800));  // IPv4, tagged or not
    EXPECT_GE(c.ethertypes.at(0x0800).packets, 10u);
    EXPECT_TRUE(c.ethertypes.count(0x0806));  // ARP before the first ping
    EXPECT_EQ(c.drops, 0u);
    // Tagged frames are counted under their inner type, never as 0x8100.
    EXPECT_FALSE(c.ethertypes.count(0x8100));
    EXPECT_FALSE(c.ethertypes.count(0x86dd)) << "IPv6 chatter is off in these tests";
}

TEST_F(Capture, DirectionIsFromTheNodesPointOfView) {
    auto w = Worker::start("rlcap0");
    ASSERT_TRUE(w.ok()) << w.status().message();
    // Nobody has 10.9.0.99: the node broadcasts ARP requests and nothing comes back.
    // One-way traffic, so swapped directions can't hide behind symmetric counts.
    node.exec("ping -c 2 -i 0.3 -W 1 10.9.0.99");
    const Counters c = wait_for(*w.value(), [](const Counters& x) {
        return x.ethertypes.count(0x0806) != 0 && x.ethertypes.at(0x0806).packets >= 2;
    });
    ASSERT_TRUE(c.ethertypes.count(0x0806));
    EXPECT_GE(c.ethertypes.at(0x0806).packets, 2u);
    EXPECT_EQ(c.from_node.packets, c.total.packets);  // all of it came from the node
    EXPECT_EQ(c.to_node.packets, 0u);
}

TEST_F(Capture, SurvivesLinkDownAndStopsWhenTheInterfaceIsGone) {
    auto w = Worker::start("rlcap0");
    ASSERT_TRUE(w.ok()) << w.status().message();
    Worker& worker = *w.value();

    sh("ip link set rlcap0 down");
    std::this_thread::sleep_for(std::chrono::milliseconds(200));
    EXPECT_TRUE(worker.running()) << worker.error();
    sh("ip link set rlcap0 up");
    node.exec("ping -c 2 -i 0.2 -W 1 10.9.0.1");
    const Counters c = wait_for(worker, [](const Counters& x) { return x.total.packets >= 4; });
    EXPECT_GE(c.total.packets, 4u) << "capture resumes after down/up";

    sh("ip link del rlcap0");
    for (int i = 0; i < 80 && worker.running(); ++i) {  // checked once a second
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    EXPECT_FALSE(worker.running());
    EXPECT_NE(worker.error().find("gone"), std::string::npos) << worker.error();
}

TEST(CaptureStart, MissingInterfaceIsAnError) {
    auto w = Worker::start("rlnope0");
    ASSERT_FALSE(w.ok());
    EXPECT_NE(w.status().message().find("rlnope0"), std::string::npos);
}

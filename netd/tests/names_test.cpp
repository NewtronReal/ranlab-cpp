#include "netfab/names.hpp"

#include <gtest/gtest.h>

namespace ranlab::netfab {
namespace {

// Published FNV-1a test vectors, plus values cross-checked with an independent
// Python implementation.
TEST(Fnv1a32, KnownVectors) {
    EXPECT_EQ(fnv1a32(""), 0x811c9dc5U);
    EXPECT_EQ(fnv1a32("a"), 0xe40c292cU);
    EXPECT_EQ(fnv1a32("foobar"), 0xbf9cf968U);
    EXPECT_EQ(fnv1a32(std::string("lab\0sw0", 7)), 0xf16fdb4aU);
}

TEST(Names, BridgeAndPortNamesFitIfnamsiz) {
    EXPECT_EQ(bridge_name("lab", "sw0"), "rlbr-f16fdb4a");
    EXPECT_EQ(port_name("two-node-vlan", "a", "eth1"), "rl0e48f3c5");
    const std::string longest = bridge_name(std::string(32, 'x'), std::string(32, 'y'));
    EXPECT_LE(longest.size(), 15U);
    EXPECT_TRUE(is_managed_name(longest));
    EXPECT_TRUE(is_managed_name(port_name("l", "n", "i")));
}

TEST(Names, Deterministic) {
    EXPECT_EQ(port_name("lab", "ru1", "fh0"), port_name("lab", "ru1", "fh0"));
    EXPECT_NE(port_name("lab", "ru1", "fh0"), port_name("lab", "ru1", "mp0"));
}

TEST(Names, SeparatorPreventsAmbiguity) {
    // Without the NUL separator, ("ab","c") and ("a","bc") would be the same input.
    EXPECT_NE(bridge_name("ab", "c"), bridge_name("a", "bc"));
}

TEST(Names, Aliases) {
    EXPECT_EQ(port_alias("fh-smoke", "ru1", "fh0"), "ranlab:fh-smoke/ru1/fh0");
    EXPECT_EQ(bridge_alias("fh-smoke", "sw0"), "ranlab:fh-smoke/sw0");
}

TEST(Names, OnlyRlNamesAreManaged) {
    for (const char* ok : {"rlbr-0a1b2c3d", "rl0e48f3c5", "rlpf-br0"}) {
        EXPECT_TRUE(is_managed_name(ok)) << ok;
    }
    for (const char* no : {"eth0", "docker0", "lo", "rl", "r", "", "wlan0", "brl0"}) {
        EXPECT_FALSE(is_managed_name(no)) << no;
    }
}

TEST(Names, ValidIfname) {
    EXPECT_TRUE(is_valid_ifname("fh0.100"));
    EXPECT_TRUE(is_valid_ifname(std::string(15, 'a')));
    EXPECT_FALSE(is_valid_ifname(std::string(16, 'a')));
    EXPECT_FALSE(is_valid_ifname("a/b"));
    EXPECT_FALSE(is_valid_ifname("a b"));
    EXPECT_FALSE(is_valid_ifname("a:b"));
    EXPECT_FALSE(is_valid_ifname(".."));
}

}  // namespace
}  // namespace ranlab::netfab

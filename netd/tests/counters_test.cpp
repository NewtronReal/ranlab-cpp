#include "capture/counters.hpp"

#include <gtest/gtest.h>

#include <cstdint>
#include <vector>

using ranlab::capture::classify;
using ranlab::capture::Counters;

namespace {
// dst(6) src(6) then the given bytes.
std::vector<std::uint8_t> frame(std::vector<std::uint8_t> rest) {
    std::vector<std::uint8_t> f(12, 0xaa);
    f.insert(f.end(), rest.begin(), rest.end());
    f.resize(std::max<std::size_t>(f.size(), 60), 0);  // pad like a real minimum frame
    return f;
}
}  // namespace

TEST(Classify, Untagged) {
    const auto f = frame({0x08, 0x00});
    const auto info = classify(f.data(), f.size(), false, 0);
    EXPECT_EQ(info.vlan, 0);
    EXPECT_EQ(info.ethertype, 0x0800);
}

TEST(Classify, TagInTheBytes) {
    // 0x8100, then PCP 5 + VLAN 100 (0xa064), then eCPRI.
    const auto f = frame({0x81, 0x00, 0xa0, 0x64, 0xae, 0xfe});
    const auto info = classify(f.data(), f.size(), false, 0);
    EXPECT_EQ(info.vlan, 100);  // the priority bits are masked off
    EXPECT_EQ(info.ethertype, 0xaefe);
}

TEST(Classify, TagStrippedIntoMetadata) {
    const auto f = frame({0x88, 0xf7});  // PTP, tag already removed by the kernel
    const auto info = classify(f.data(), f.size(), true, 0x2000 | 200);
    EXPECT_EQ(info.vlan, 200);
    EXPECT_EQ(info.ethertype, 0x88f7);
}

TEST(Classify, QinQCountsTheOuterTag) {
    const auto f = frame({0x88, 0xa8, 0x00, 0x0a, 0x81, 0x00, 0x00, 0x14, 0x08, 0x06});
    const auto info = classify(f.data(), f.size(), false, 0);
    EXPECT_EQ(info.vlan, 10);
    EXPECT_EQ(info.ethertype, 0x0806);
}

TEST(Classify, ShortAndOddFrames) {
    const std::uint8_t tiny[10] = {};
    EXPECT_EQ(classify(tiny, sizeof tiny, false, 0).ethertype, 0);
    std::vector<std::uint8_t> cut(12, 0);  // ends inside a tag
    cut.insert(cut.end(), {0x81, 0x00, 0x00});
    EXPECT_EQ(classify(cut.data(), cut.size(), false, 0).ethertype, 0);
    const auto llc = frame({0x00, 0x2e});  // 802.3: a length, not a type
    EXPECT_EQ(classify(llc.data(), llc.size(), false, 0).ethertype, 0);
}

TEST(Counters, AddsAndSerializes) {
    Counters c;
    c.add({100, 0xaefe}, 1000, false);
    c.add({100, 0xaefe}, 500, true);
    c.add({0, 0x0806}, 60, true);
    c.drops = 3;
    const auto j = c.to_json();
    EXPECT_EQ(j["packets"], 3);
    EXPECT_EQ(j["bytes"], 1560);
    EXPECT_EQ(j["drops"], 3);
    EXPECT_EQ(j["from_node"]["bytes"], 1000);
    EXPECT_EQ(j["to_node"]["packets"], 2);
    EXPECT_EQ(j["vlans"]["100"]["packets"], 2);
    EXPECT_EQ(j["vlans"]["0"]["bytes"], 60);
    EXPECT_EQ(j["ethertypes"]["0xaefe"]["bytes"], 1500);
    EXPECT_EQ(j["ethertypes"]["0x0806"]["packets"], 1);
}

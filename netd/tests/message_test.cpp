#include "netlink/message.hpp"

#include <gtest/gtest.h>
#include <linux/if_link.h>
#include <linux/netlink.h>
#include <linux/rtnetlink.h>

#include <cstring>

namespace ranlab::netlink {
namespace {

template <typename T>
T read_at(const std::vector<std::uint8_t>& b, std::size_t off) {
    T v;
    std::memcpy(&v, &b[off], sizeof v);
    return v;
}

TEST(Align4, RoundsUp) {
    EXPECT_EQ(align4(0), 0U);
    EXPECT_EQ(align4(1), 4U);
    EXPECT_EQ(align4(4), 4U);
    EXPECT_EQ(align4(5), 8U);
}

TEST(Message, HeaderFieldsAndLength) {
    Message m(RTM_NEWLINK, NLM_F_REQUEST | NLM_F_ACK);
    ifinfomsg ifi{};
    m.put_header(ifi);
    const auto& b = m.finish(42, 7);
    const auto h = read_at<nlmsghdr>(b, 0);
    EXPECT_EQ(h.nlmsg_len, b.size());
    EXPECT_EQ(h.nlmsg_type, RTM_NEWLINK);
    EXPECT_EQ(h.nlmsg_flags, NLM_F_REQUEST | NLM_F_ACK);
    EXPECT_EQ(h.nlmsg_seq, 42U);
    EXPECT_EQ(h.nlmsg_pid, 7U);
    EXPECT_EQ(b.size(), sizeof(nlmsghdr) + sizeof(ifinfomsg));
}

TEST(Message, StringAttributeIsNulTerminatedAndPadded) {
    Message m(RTM_NEWLINK, NLM_F_REQUEST);
    const std::size_t start = m.bytes().size();
    m.put_string(IFLA_IFNAME, "rl12345");  // 7 chars + NUL = 8
    const auto& b = m.bytes();
    const auto a = read_at<rtattr>(b, start);
    EXPECT_EQ(a.rta_type, IFLA_IFNAME);
    EXPECT_EQ(a.rta_len, sizeof(rtattr) + 8);
    EXPECT_EQ(b.size() % 4, 0U);
    EXPECT_STREQ(reinterpret_cast<const char*>(&b[start + sizeof(rtattr)]), "rl12345");
}

TEST(Message, OddSizedAttributeIsPadded) {
    Message m(RTM_NEWLINK, NLM_F_REQUEST);
    const std::size_t start = m.bytes().size();
    m.put_u8(IFLA_BR_VLAN_FILTERING, 1);
    const auto a = read_at<rtattr>(m.bytes(), start);
    EXPECT_EQ(a.rta_len, sizeof(rtattr) + 1);  // length excludes padding...
    EXPECT_EQ(m.bytes().size(), start + 8);    // ...but the buffer is padded to 4
}

TEST(Message, NestedAttributeLengthCoversChildren) {
    Message m(RTM_NEWLINK, NLM_F_REQUEST);
    const std::size_t outer = m.begin_nested(IFLA_LINKINFO);
    m.put_string(IFLA_INFO_KIND, "bridge");  // 4 + 7 = 11 -> padded to 12
    const std::size_t inner = m.begin_nested(IFLA_INFO_DATA);
    m.put_u8(IFLA_BR_VLAN_FILTERING, 1);  // 4 + 1 = 5 -> padded to 8
    m.end_nested(inner);
    m.end_nested(outer);
    const auto& b = m.bytes();
    const auto o = read_at<rtattr>(b, outer);
    const auto i = read_at<rtattr>(b, inner);
    EXPECT_EQ(o.rta_type, IFLA_LINKINFO | NLA_F_NESTED);
    EXPECT_EQ(i.rta_type, IFLA_INFO_DATA | NLA_F_NESTED);
    EXPECT_EQ(i.rta_len, 4U + 8U);
    EXPECT_EQ(o.rta_len, 4U + 12U + 12U);
    EXPECT_EQ(outer + o.rta_len, b.size());
}

}  // namespace
}  // namespace ranlab::netlink

// Building rtnetlink messages.
//
// A netlink message is:
//
//   struct nlmsghdr   16 bytes: total length, type (RTM_NEWLINK...), flags, seq, pid
//   family header     e.g. struct ifinfomsg for link messages
//   attributes        type-length-value records (struct rtattr + payload), each padded
//                     to 4 bytes; an attribute can contain nested attributes
//
// The kernel's NLMSG_* and RTA_* macros do the arithmetic with C casts; this class
// does the same with explicit, checked C++ code.
#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

namespace ranlab::netlink {

// Netlink pads everything to 4 bytes.
constexpr std::size_t align4(std::size_t n) { return (n + 3U) & ~std::size_t{3}; }

class Message {
  public:
    // type: RTM_NEWLINK, RTM_DELLINK, ...; flags: NLM_F_REQUEST | NLM_F_ACK | ...
    Message(std::uint16_t type, std::uint16_t flags);

    // Appends the family-specific header (e.g. ifinfomsg). Call once, before attributes.
    template <typename Header>
    void put_header(const Header& h) {
        put_bytes(&h, sizeof h);
    }

    void put_attr(std::uint16_t type, const void* data, std::size_t len);
    // ORs `flags` into the header's flags (e.g. NLM_F_DUMP).
    void add_flags(std::uint16_t flags);
    void put_u8(std::uint16_t type, std::uint8_t v) { put_attr(type, &v, sizeof v); }
    void put_u16(std::uint16_t type, std::uint16_t v) { put_attr(type, &v, sizeof v); }
    void put_u32(std::uint16_t type, std::uint32_t v) { put_attr(type, &v, sizeof v); }
    // Strings are sent NUL-terminated, as the kernel expects for names.
    void put_string(std::uint16_t type, const std::string& s) {
        put_attr(type, s.c_str(), s.size() + 1);
    }

    // Nested attributes: begin_nested() returns a marker; end_nested() fills in the
    // nest's length once its children have been added. `flag` sets NLA_F_NESTED;
    // leave it off for attributes whose payload is a struct followed by attributes
    // (e.g. VETH_INFO_PEER holds an ifinfomsg, then the peer's attributes).
    std::size_t begin_nested(std::uint16_t type, bool flag = true);
    void end_nested(std::size_t marker);

    // Sets the sequence number and port id, fixes up the total length, and returns
    // the bytes to send.
    const std::vector<std::uint8_t>& finish(std::uint32_t seq, std::uint32_t pid = 0);

    const std::vector<std::uint8_t>& bytes() const { return buf_; }

  private:
    void put_bytes(const void* data, std::size_t len);  // appends and pads to 4 bytes
    void write_u16_at(std::size_t offset, std::uint16_t v);
    void write_u32_at(std::size_t offset, std::uint32_t v);

    std::vector<std::uint8_t> buf_;
};

}  // namespace ranlab::netlink

// Reading netlink attributes (the TLVs that Message writes).
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace ranlab::netlink {

// One attribute: its type and a view of its payload inside a received buffer.
// The view is only valid while that buffer lives.
struct Attr {
    std::uint16_t type = 0;  // NLA_F_NESTED / NLA_F_NET_BYTEORDER bits removed
    const std::uint8_t* data = nullptr;
    std::size_t len = 0;

    std::string str() const;  // a NUL-terminated string payload
    std::uint8_t u8() const;
    std::uint16_t u16() const;
    std::uint32_t u32() const;
    std::vector<Attr> nested() const;  // the attributes inside this one
};

// Walks the attributes in [data, data + len). Stops at the first malformed one,
// so a truncated or hostile buffer yields fewer attributes, never a crash.
std::vector<Attr> parse_attrs(const std::uint8_t* data, std::size_t len);

// The first attribute of `type`, or nullptr.
const Attr* find_attr(const std::vector<Attr>& attrs, std::uint16_t type);

}  // namespace ranlab::netlink

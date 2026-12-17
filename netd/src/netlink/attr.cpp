#include "netlink/attr.hpp"

#include <linux/netlink.h>

#include <cstring>

#include "netlink/message.hpp"

namespace ranlab::netlink {
namespace {

template <typename T>
T read_value(const Attr& a) {
    T v{};
    std::memcpy(&v, a.data, a.len < sizeof v ? a.len : sizeof v);  // short payload: zero-filled
    return v;
}

}  // namespace

std::string Attr::str() const {
    const auto* s = reinterpret_cast<const char*>(data);
    return std::string(s, strnlen(s, len));
}
std::uint8_t Attr::u8() const { return read_value<std::uint8_t>(*this); }
std::uint16_t Attr::u16() const { return read_value<std::uint16_t>(*this); }
std::uint32_t Attr::u32() const { return read_value<std::uint32_t>(*this); }
std::vector<Attr> Attr::nested() const { return parse_attrs(data, len); }

std::vector<Attr> parse_attrs(const std::uint8_t* data, std::size_t len) {
    std::vector<Attr> out;
    std::size_t off = 0;
    while (off + sizeof(nlattr) <= len) {
        nlattr h{};
        std::memcpy(&h, data + off, sizeof h);
        if (h.nla_len < sizeof(nlattr) || off + h.nla_len > len) break;  // malformed: stop
        Attr a;
        a.type = static_cast<std::uint16_t>(h.nla_type & NLA_TYPE_MASK);
        a.data = data + off + sizeof(nlattr);
        a.len = h.nla_len - sizeof(nlattr);
        out.push_back(a);
        off += align4(h.nla_len);
    }
    return out;
}

const Attr* find_attr(const std::vector<Attr>& attrs, std::uint16_t type) {
    for (const auto& a : attrs) {
        if (a.type == type) return &a;
    }
    return nullptr;
}

}  // namespace ranlab::netlink

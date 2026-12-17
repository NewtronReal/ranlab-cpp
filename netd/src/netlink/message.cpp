#include "netlink/message.hpp"

#include <linux/netlink.h>
#include <linux/rtnetlink.h>

#include <stdexcept>

namespace ranlab::netlink {

Message::Message(std::uint16_t type, std::uint16_t flags) {
    nlmsghdr h{};
    h.nlmsg_type = type;
    h.nlmsg_flags = flags;
    put_bytes(&h, sizeof h);  // length, seq and pid are filled in by finish()
}

void Message::put_bytes(const void* data, std::size_t len) {
    const auto* p = static_cast<const std::uint8_t*>(data);
    buf_.insert(buf_.end(), p, p + len);
    buf_.resize(align4(buf_.size()), 0);  // zero padding
}

void Message::write_u16_at(std::size_t offset, std::uint16_t v) {
    std::memcpy(&buf_[offset], &v, sizeof v);  // memcpy: no unaligned or aliasing UB
}

void Message::write_u32_at(std::size_t offset, std::uint32_t v) {
    std::memcpy(&buf_[offset], &v, sizeof v);
}

void Message::put_attr(std::uint16_t type, const void* data, std::size_t len) {
    const std::size_t total = sizeof(rtattr) + len;  // rta_len excludes trailing padding
    if (total > UINT16_MAX) throw std::length_error("netlink attribute too large");
    rtattr a{};
    a.rta_len = static_cast<std::uint16_t>(total);
    a.rta_type = type;
    const std::size_t start = buf_.size();
    buf_.resize(start + sizeof a);
    std::memcpy(&buf_[start], &a, sizeof a);
    if (len > 0) put_bytes(data, len);
}

std::size_t Message::begin_nested(std::uint16_t type, bool flag) {
    const std::size_t marker = buf_.size();
    // NLA_F_NESTED tells the kernel this attribute holds attributes; newer kernels
    // require it for some families.
    put_attr(flag ? static_cast<std::uint16_t>(type | NLA_F_NESTED) : type, nullptr, 0);
    return marker;
}

void Message::end_nested(std::size_t marker) {
    const std::size_t len = buf_.size() - marker;
    if (len > UINT16_MAX) throw std::length_error("netlink nested attribute too large");
    write_u16_at(marker + offsetof(rtattr, rta_len), static_cast<std::uint16_t>(len));
}

const std::vector<std::uint8_t>& Message::finish(std::uint32_t seq, std::uint32_t pid) {
    write_u32_at(offsetof(nlmsghdr, nlmsg_len), static_cast<std::uint32_t>(buf_.size()));
    write_u32_at(offsetof(nlmsghdr, nlmsg_seq), seq);
    write_u32_at(offsetof(nlmsghdr, nlmsg_pid), pid);
    return buf_;
}

}  // namespace ranlab::netlink

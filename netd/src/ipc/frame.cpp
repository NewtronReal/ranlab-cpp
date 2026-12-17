#include "ipc/frame.hpp"

#include <stdexcept>

namespace ranlab::ipc {

std::string encode_frame(const std::string& payload) {
    if (payload.size() > kMaxPayload) throw std::length_error("frame payload too large");
    const auto n = static_cast<std::uint32_t>(payload.size());
    std::string out;
    out.reserve(4 + payload.size());
    // Big-endian ("network order"): most significant byte first, whatever the CPU.
    out.push_back(static_cast<char>((n >> 24) & 0xFFU));
    out.push_back(static_cast<char>((n >> 16) & 0xFFU));
    out.push_back(static_cast<char>((n >> 8) & 0xFFU));
    out.push_back(static_cast<char>(n & 0xFFU));
    out += payload;
    return out;
}

FrameReader::Next FrameReader::next(std::string& payload) {
    if (buf_.size() < 4) return Next::kNeedMore;
    std::uint32_t n = 0;
    for (int i = 0; i < 4; ++i) {
        n = (n << 8) | static_cast<unsigned char>(buf_[static_cast<std::size_t>(i)]);
    }
    if (n > kMaxPayload) return Next::kTooLarge;
    if (buf_.size() < 4 + static_cast<std::size_t>(n)) return Next::kNeedMore;
    payload.assign(buf_, 4, n);
    buf_.erase(0, 4 + static_cast<std::size_t>(n));
    return Next::kFrame;
}

}  // namespace ranlab::ipc

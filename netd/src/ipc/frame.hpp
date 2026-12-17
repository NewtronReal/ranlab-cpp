// Length-prefixed frames on a byte stream (see proto/netd.md, "Framing").
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

namespace ranlab::ipc {

constexpr std::uint32_t kMaxPayload = 1U << 20;  // 1 MiB

// 4-byte big-endian payload length, then the payload.
// Throws std::length_error if the payload is larger than kMaxPayload.
std::string encode_frame(const std::string& payload);

// Collects bytes as they arrive and hands out complete payloads.
class FrameReader {
  public:
    enum class Next { kNeedMore, kFrame, kTooLarge };

    void feed(const char* data, std::size_t len) { buf_.append(data, len); }
    // kFrame: `payload` holds the next complete payload.
    // kTooLarge: the peer announced more than kMaxPayload; the stream is unusable.
    Next next(std::string& payload);

  private:
    std::string buf_;
};

}  // namespace ranlab::ipc

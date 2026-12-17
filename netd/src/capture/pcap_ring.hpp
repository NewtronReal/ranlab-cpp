// A size-capped ring of pcapng files for one port.
//
// The ring is a directory of segments (seg-000001.pcapng, ...), each starting with
// its own SHB + IDB, so each is a valid file and any run of them concatenates
// into one. When the newest segment would grow past `segment_bytes`, a new one is
// started. When there are more than `segments`, the oldest is deleted.
//
// Readers get *file descriptors*, not paths. Each segment keeps a read-only
// descriptor open from the moment it is created. snapshot() hands out dup()s of
// those, with the number of bytes that are complete records. A segment deleted
// by rotation stays readable through a descriptor someone still holds: on Unix,
// unlink() removes the name, and the data lives until the last descriptor
// closes. So a download never races with rotation.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "common/status.hpp"

namespace ranlab::capture {

struct RingLimits {
    std::size_t segment_bytes = 4u << 20;  // 4 MiB a segment
    unsigned segments = 4;                 // so at most 16 MiB of the newest traffic
};

class PcapRing {
  public:
    // Creates `dir` (0700). `header` is written at the start of every segment.
    static Result<std::unique_ptr<PcapRing>> open(std::string dir, std::string header,
                                                  const RingLimits& limits);
    ~PcapRing();  // closes everything and removes the files and the directory
    PcapRing(const PcapRing&) = delete;
    PcapRing& operator=(const PcapRing&) = delete;

    // Appends whole records (one ring block's worth). On an I/O error the ring
    // stops writing and remembers why; capture counting goes on regardless.
    void write(const std::string& records);

    struct Piece {
        int fd;               // a dup: the caller closes it
        std::uint64_t bytes;  // read this many bytes from offset 0
    };
    // Oldest first. Empty when the ring has failed or nothing was written yet.
    std::vector<Piece> snapshot() const;

    std::string error() const;
    std::uint64_t bytes() const;  // complete bytes in the ring now
    std::size_t segments() const;

  private:
    PcapRing() = default;
    Status rotate();

    struct Segment {
        std::string path;
        int wfd = -1;
        int rfd = -1;
        std::uint64_t bytes = 0;  // complete records only
    };
    std::string dir_;
    std::string header_;
    RingLimits limits_;
    unsigned next_seq_ = 1;
    mutable std::mutex mu_;
    std::deque<Segment> segs_;
    std::string error_;
};

}  // namespace ranlab::capture

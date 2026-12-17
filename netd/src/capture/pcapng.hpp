// A small pcapng writer (the format Wireshark saves by default).
//
// A pcapng file is a list of *blocks*. Every block is
//
//     type (4 bytes) | total length (4) | body ... | total length again (4)
//
// The length at both ends lets a reader walk forwards and backwards. Everything
// is padded to 4 bytes. Integers are in the writer's byte order; the Section
// Header Block's magic 0x1A2B3C4D tells the reader which order that is.
//
// The three blocks used here:
//   SHB (Section Header Block): starts a section; the byte-order magic.
//   IDB (Interface Description Block): link type (Ethernet), snap length, name,
//       and the timestamp resolution (nanoseconds here).
//   EPB (Enhanced Packet Block): one frame, with a timestamp, the captured and
//       original lengths, and a flags option carrying the direction.
//
// A file may hold several sections, one after another, so pcapng files can
// simply be concatenated. The download endpoint relies on that.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

namespace ranlab::capture::pcapng {

constexpr std::uint32_t kShb = 0x0A0D0D0A;
constexpr std::uint32_t kIdb = 0x00000001;
constexpr std::uint32_t kEpb = 0x00000006;
constexpr std::uint32_t kByteOrderMagic = 0x1A2B3C4D;
constexpr std::uint16_t kLinkTypeEthernet = 1;

enum class Direction : std::uint32_t { kUnknown = 0, kInbound = 1, kOutbound = 2 };

// The start of every file (and of every section): an SHB then one IDB.
std::string file_header(const std::string& ifname, const std::string& description,
                        std::uint32_t snaplen, const std::string& application);

// An 802.1Q tag the kernel removed, to put back into the frame.
struct Tag {
    bool present = false;
    std::uint16_t tpid = 0x8100;
    std::uint16_t tci = 0;  // priority (3 bits), DEI (1), VLAN id (12)
};

// Appends one EPB. `caplen` bytes of `frame` were captured out of `origlen` on
// the wire. With `tag.present`, the tag is inserted after the MAC addresses, so
// the file shows the frame as it was on the wire.
void append_packet(std::string& out, std::uint64_t ts_ns, const std::uint8_t* frame,
                   std::uint32_t caplen, std::uint32_t origlen, Direction dir, const Tag& tag);

}  // namespace ranlab::capture::pcapng

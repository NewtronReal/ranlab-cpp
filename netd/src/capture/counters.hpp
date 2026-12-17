// Per-port traffic counters, and the frame classifier that feeds them.
//
// A frame on a trunk port carries an 802.1Q tag: 4 bytes after the MAC addresses,
// TPID 0x8100 (or 0x88a8 for 802.1ad), then a 12-bit VLAN id, then the real
// EtherType. The kernel often *removes* that tag and keeps it in packet metadata
// (VLAN offload). The capture ring then reports it in tp_vlan_tci and the frame
// bytes look untagged. classify() handles both.
#pragma once

#include <cstddef>
#include <cstdint>
#include <map>
#include <nlohmann/json.hpp>

namespace ranlab::capture {

struct FrameInfo {
    std::uint16_t vlan = 0;       // 0: untagged
    std::uint16_t ethertype = 0;  // 0: not an EtherType (an 802.3 length field, or too short)
};

// `aux_vlan` says the kernel stripped a tag and its TCI is `aux_tci`.
FrameInfo classify(const std::uint8_t* frame, std::size_t len, bool aux_vlan,
                   std::uint16_t aux_tci);

struct Count {
    std::uint64_t packets = 0;
    std::uint64_t bytes = 0;
    void add(std::uint64_t len) {
        ++packets;
        bytes += len;
    }
};

// Directions are named from the node's point of view. Capture runs on the host
// end of the veth, so what the host end *receives* came from the node.
struct Counters {
    Count total;
    Count from_node;
    Count to_node;
    std::uint64_t drops = 0;  // the ring was full: the kernel couldn't hand us a frame
    std::map<std::uint16_t, Count> vlans;
    std::map<std::uint16_t, Count> ethertypes;

    void add(const FrameInfo& f, std::uint64_t len, bool to_node_dir);
    nlohmann::json to_json() const;
};

// "0x88f7" (lower case, 4 digits), the key used in JSON.
std::string ethertype_key(std::uint16_t ethertype);

}  // namespace ranlab::capture

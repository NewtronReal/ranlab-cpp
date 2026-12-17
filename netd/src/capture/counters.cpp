#include "capture/counters.hpp"

#include <cstdio>
#include <string>

namespace ranlab::capture {
namespace {

std::uint16_t be16(const std::uint8_t* p) { return static_cast<std::uint16_t>((p[0] << 8) | p[1]); }

constexpr std::uint16_t kVlan = 0x8100;
constexpr std::uint16_t kQinQ = 0x88a8;

nlohmann::json count_json(const Count& c) { return {{"packets", c.packets}, {"bytes", c.bytes}}; }

}  // namespace

FrameInfo classify(const std::uint8_t* frame, std::size_t len, bool aux_vlan,
                   std::uint16_t aux_tci) {
    FrameInfo f;
    if (len < 14) return f;  // not even an Ethernet header
    std::size_t off = 12;    // after destination and source MAC
    if (aux_vlan) {
        f.vlan = aux_tci & 0x0fff;  // the low 12 bits; the top 4 are priority and DEI
    }
    std::uint16_t type = be16(frame + off);
    // A tag still in the bytes (no offload, or a second tag under a stripped one).
    // Only the outermost tag is counted as "the VLAN".
    while ((type == kVlan || type == kQinQ) && len >= off + 6) {
        if (f.vlan == 0) f.vlan = be16(frame + off + 2) & 0x0fff;
        off += 4;
        type = be16(frame + off);
    }
    if (type == kVlan || type == kQinQ) return f;  // truncated inside a tag
    f.ethertype = type >= 0x0600 ? type : 0;       // below 0x600 it is an 802.3 length
    return f;
}

void Counters::add(const FrameInfo& f, std::uint64_t len, bool to_node_dir) {
    total.add(len);
    (to_node_dir ? to_node : from_node).add(len);
    vlans[f.vlan].add(len);
    ethertypes[f.ethertype].add(len);
}

std::string ethertype_key(std::uint16_t ethertype) {
    char buf[8];
    std::snprintf(buf, sizeof buf, "0x%04x", static_cast<unsigned>(ethertype));
    return buf;
}

nlohmann::json Counters::to_json() const {
    nlohmann::json v = nlohmann::json::object();
    for (const auto& [id, c] : vlans) v[std::to_string(id)] = count_json(c);
    nlohmann::json e = nlohmann::json::object();
    for (const auto& [type, c] : ethertypes) e[ethertype_key(type)] = count_json(c);
    return {{"packets", total.packets},
            {"bytes", total.bytes},
            {"drops", drops},
            {"from_node", count_json(from_node)},
            {"to_node", count_json(to_node)},
            {"vlans", v},
            {"ethertypes", e}};
}

}  // namespace ranlab::capture

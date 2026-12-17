#include "netfab/names.hpp"

#include <cstdio>

namespace ranlab::netfab {
namespace {

std::string hex8(std::uint32_t v) {
    char out[9];
    std::snprintf(out, sizeof out, "%08x", v);
    return out;
}

}  // namespace

std::uint32_t fnv1a32(const std::string& data) {
    std::uint32_t h = 2166136261U;  // FNV offset basis
    for (const char c : data) {
        h ^= static_cast<std::uint8_t>(c);
        h *= 16777619U;  // FNV prime
    }
    return h;
}

// A NUL separator keeps ("ab","c") and ("a","bc") from hashing the same.
std::string bridge_name(const std::string& lab, const std::string& sw) {
    return "rlbr-" + hex8(fnv1a32(lab + '\0' + sw));
}

std::string port_name(const std::string& lab, const std::string& node, const std::string& iface) {
    return "rl" + hex8(fnv1a32(lab + '\0' + node + '\0' + iface));
}

std::string port_alias(const std::string& lab, const std::string& node, const std::string& iface) {
    return "ranlab:" + lab + "/" + node + "/" + iface;
}

std::string bridge_alias(const std::string& lab, const std::string& sw) {
    return "ranlab:" + lab + "/" + sw;
}

bool is_valid_ifname(const std::string& name) {
    if (name.empty() || name.size() > 15 || name == "." || name == "..") return false;
    for (const char c : name) {
        if (c == '/' || c == ':' || c <= ' ' || c == 0x7f) return false;
    }
    return true;
}

bool is_managed_name(const std::string& name) {
    return is_valid_ifname(name) && name.size() > 2 && name.compare(0, 2, "rl") == 0;
}

}  // namespace ranlab::netfab

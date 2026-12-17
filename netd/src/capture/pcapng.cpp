#include "capture/pcapng.hpp"

#include <cstring>

namespace ranlab::capture::pcapng {
namespace {

constexpr std::uint16_t kOptEnd = 0;
constexpr std::uint16_t kShbUserAppl = 4;
constexpr std::uint16_t kIfName = 2;
constexpr std::uint16_t kIfDescription = 3;
constexpr std::uint16_t kIfTsResol = 9;
constexpr std::uint16_t kEpbFlags = 2;

std::size_t pad4(std::size_t n) { return (4 - n % 4) % 4; }

template <class T>
void put(std::string& out, T v) {  // host byte order: the SHB magic says which
    char b[sizeof v];
    std::memcpy(b, &v, sizeof v);
    out.append(b, sizeof v);
}

void put_option(std::string& out, std::uint16_t code, const void* data, std::size_t len) {
    put<std::uint16_t>(out, code);
    put<std::uint16_t>(out, static_cast<std::uint16_t>(len));
    out.append(static_cast<const char*>(data), len);
    out.append(pad4(len), '\0');
}

// Wraps a body into a block: type, length, body, length.
void put_block(std::string& out, std::uint32_t type, const std::string& body) {
    const auto total = static_cast<std::uint32_t>(12 + body.size());  // body is padded
    put(out, type);
    put(out, total);
    out += body;
    put(out, total);
}

}  // namespace

std::string file_header(const std::string& ifname, const std::string& description,
                        std::uint32_t snaplen, const std::string& application) {
    std::string out;
    std::string shb;
    put(shb, kByteOrderMagic);
    put<std::uint16_t>(shb, 1);  // version 1.0
    put<std::uint16_t>(shb, 0);
    put<std::int64_t>(shb, -1);  // section length: not known in advance
    put_option(shb, kShbUserAppl, application.data(), application.size());
    put_option(shb, kOptEnd, nullptr, 0);
    put_block(out, kShb, shb);

    std::string idb;
    put(idb, kLinkTypeEthernet);
    put<std::uint16_t>(idb, 0);  // reserved
    put(idb, snaplen);
    put_option(idb, kIfName, ifname.data(), ifname.size());
    if (!description.empty()) {
        put_option(idb, kIfDescription, description.data(), description.size());
    }
    const std::uint8_t nanoseconds = 9;  // 10^-9: timestamps are in ns
    put_option(idb, kIfTsResol, &nanoseconds, 1);
    put_option(idb, kOptEnd, nullptr, 0);
    put_block(out, kIdb, idb);
    return out;
}

void append_packet(std::string& out, std::uint64_t ts_ns, const std::uint8_t* frame,
                   std::uint32_t caplen, std::uint32_t origlen, Direction dir, const Tag& tag) {
    const bool insert = tag.present && caplen >= 12;
    const std::uint32_t extra = insert ? 4 : 0;
    const std::uint32_t len = caplen + extra;
    const std::size_t body = 20 + len + pad4(len) + 8 /* flags */ + 4 /* end */;
    const auto total = static_cast<std::uint32_t>(12 + body);
    out.reserve(out.size() + total);
    put(out, kEpb);
    put(out, total);
    put<std::uint32_t>(out, 0);  // interface 0: the IDB in this section
    put(out, static_cast<std::uint32_t>(ts_ns >> 32));
    put(out, static_cast<std::uint32_t>(ts_ns & 0xffffffffU));
    put(out, len);
    put(out, origlen + extra);
    const char* bytes = reinterpret_cast<const char*>(frame);
    if (insert) {
        out.append(bytes, 12);  // destination and source MAC
        // The tag is big-endian on the wire, whatever the host order.
        const char t[4] = {static_cast<char>(tag.tpid >> 8), static_cast<char>(tag.tpid & 0xff),
                           static_cast<char>(tag.tci >> 8), static_cast<char>(tag.tci & 0xff)};
        out.append(t, 4);
        out.append(bytes + 12, caplen - 12);
    } else {
        out.append(bytes, caplen);
    }
    out.append(pad4(len), '\0');
    const auto flags = static_cast<std::uint32_t>(dir);  // bits 0-1: direction
    put_option(out, kEpbFlags, &flags, sizeof flags);
    put_option(out, kOptEnd, nullptr, 0);
    put(out, total);
}

}  // namespace ranlab::capture::pcapng

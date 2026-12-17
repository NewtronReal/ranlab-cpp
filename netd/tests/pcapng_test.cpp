#include "capture/pcapng.hpp"

#include <fcntl.h>
#include <gtest/gtest.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

#include "capture/pcap_ring.hpp"

namespace png = ranlab::capture::pcapng;
using ranlab::capture::PcapRing;
using ranlab::capture::RingLimits;

namespace {

std::uint32_t u32(const std::string& s, std::size_t off) {
    std::uint32_t v;
    std::memcpy(&v, s.data() + off, 4);
    return v;
}

// Walks the blocks; checks both length fields and 4-byte alignment.
std::vector<std::uint32_t> block_types(const std::string& file) {
    std::vector<std::uint32_t> types;
    std::size_t off = 0;
    while (off < file.size()) {
        EXPECT_LE(off + 12, file.size());
        const auto len = u32(file, off + 4);
        EXPECT_EQ(len % 4, 0u) << "block at " << off;
        EXPECT_LE(off + len, file.size());
        EXPECT_EQ(u32(file, off + len - 4), len) << "trailing length at " << off;
        types.push_back(u32(file, off));
        off += len;
    }
    return types;
}

std::vector<std::uint8_t> frame(std::uint16_t ethertype, std::size_t size) {
    std::vector<std::uint8_t> f(size, 0x55);
    for (int i = 0; i < 6; ++i) f[static_cast<std::size_t>(i)] = 0xff;  // broadcast
    f[12] = static_cast<std::uint8_t>(ethertype >> 8);
    f[13] = static_cast<std::uint8_t>(ethertype & 0xff);
    return f;
}

std::string read_all(int fd, std::uint64_t n) {
    std::string out(n, '\0');
    EXPECT_EQ(::pread(fd, out.data(), n, 0), static_cast<ssize_t>(n));
    return out;
}

std::string run(const std::string& cmd) {
    std::array<char, 4096> buf{};
    std::string out;
    const std::unique_ptr<FILE, int (*)(FILE*)> p(::popen((cmd + " 2>&1").c_str(), "r"), ::pclose);
    while (p && std::fgets(buf.data(), static_cast<int>(buf.size()), p.get()) != nullptr) {
        out += buf.data();
    }
    return out;
}

class TempDir {
  public:
    TempDir() {
        char tmpl[] = "/tmp/ranlab-pcap-XXXXXX";
        path = ::mkdtemp(tmpl);
    }
    ~TempDir() { run("rm -rf " + path); }
    std::string path;
};

}  // namespace

TEST(Pcapng, HeaderAndPacketsAreWellFormedBlocks) {
    std::string file = png::file_header("rl12345678", "ranlab:x/ru1/fh0", 262144, "test");
    const auto f1 = frame(0x0800, 60);
    png::append_packet(file, 1'700'000'000'123'456'789ULL, f1.data(), 60, 60,
                       png::Direction::kInbound, {});
    const auto f2 = frame(0xaefe, 61);  // odd length: needs padding
    png::Tag tag;
    tag.present = true;
    tag.tci = static_cast<std::uint16_t>((5u << 13) | 100);  // priority 5, VLAN 100
    png::append_packet(file, 1'700'000'000'200'000'000ULL, f2.data(), 61, 61,
                       png::Direction::kOutbound, tag);
    EXPECT_EQ(block_types(file),
              (std::vector<std::uint32_t>{png::kShb, png::kIdb, png::kEpb, png::kEpb}));
    EXPECT_EQ(u32(file, 8), png::kByteOrderMagic);
    // The tagged frame grew by 4 bytes, and the tag sits after the MACs, big-endian.
    const auto tag_at = file.find(std::string("\x81\x00\xa0\x64\xae\xfe", 6));
    EXPECT_NE(tag_at, std::string::npos);
}

TEST(Pcapng, TsharkReadsWhatWeWrite) {
    if (run("command -v tshark").empty()) GTEST_SKIP() << "tshark not installed";
    TempDir dir;
    std::string file = png::file_header("rl12345678", "", 262144, "test");
    const auto f = frame(0x88f7, 64);
    png::Tag tag;
    tag.present = true;
    tag.tci = 200;
    png::append_packet(file, 1'700'000'000'000'000'001ULL, f.data(), 64, 64,
                       png::Direction::kInbound, tag);
    png::append_packet(file, 1'700'000'000'000'000'002ULL, f.data(), 64, 64,
                       png::Direction::kOutbound, {});
    const std::string path = dir.path + "/t.pcapng";
    FILE* out = std::fopen(path.c_str(), "wb");
    ASSERT_NE(out, nullptr);
    std::fwrite(file.data(), 1, file.size(), out);
    std::fclose(out);
    const auto fields =
        run("tshark -r " + path +
            " -T fields -E separator=, -e frame.len -e vlan.id -e eth.type -e vlan.etype"
            " -e frame.time_epoch -e frame.interface_name");
    // A tagged frame: eth.type is the tag (0x8100), the real type is inside it.
    EXPECT_EQ(fields,
              "68,200,0x8100,0x88f7,1700000000.000000001,rl12345678\n"
              "64,,0x88f7,,1700000000.000000002,rl12345678\n");
}

TEST(PcapRing, RotatesAndKeepsTheNewestSegments) {
    TempDir dir;
    const std::string header = png::file_header("rlx", "", 262144, "test");
    RingLimits limits;
    limits.segment_bytes = header.size() + 300;
    limits.segments = 3;
    auto r = PcapRing::open(dir.path + "/p", header, limits);
    ASSERT_TRUE(r.ok()) << r.status().message();
    PcapRing& ring = *r.value();
    const auto f = frame(0x0800, 100);
    for (int i = 0; i < 20; ++i) {
        std::string rec;
        png::append_packet(rec, static_cast<std::uint64_t>(i), f.data(), 100, 100,
                           png::Direction::kInbound, {});
        ring.write(rec);
    }
    EXPECT_EQ(ring.error(), "");
    EXPECT_EQ(ring.segments(), 3u);
    EXPECT_EQ(run("ls " + dir.path + "/p | wc -l"), "3\n");
    const auto pieces = ring.snapshot();
    ASSERT_EQ(pieces.size(), 3u);
    std::string all;
    for (const auto& p : pieces) {
        const auto data = read_all(p.fd, p.bytes);
        EXPECT_EQ(data.compare(0, header.size(), header), 0) << "each segment starts a section";
        all += data;
        ::close(p.fd);
    }
    // Concatenated segments are still one valid file of sections.
    const auto types = block_types(all);
    EXPECT_EQ(std::count(types.begin(), types.end(), png::kShb), 3);
}

TEST(PcapRing, ADescriptorOutlivesRotationAndTheRingRemovesItsFiles) {
    TempDir dir;
    const std::string header = png::file_header("rlx", "", 262144, "test");
    RingLimits limits;
    limits.segment_bytes = header.size() + 200;
    limits.segments = 1;
    const std::string ring_dir = dir.path + "/p";
    {
        auto r = PcapRing::open(ring_dir, header, limits);
        ASSERT_TRUE(r.ok());
        PcapRing& ring = *r.value();
        const auto f = frame(0x0800, 100);
        std::string rec;
        png::append_packet(rec, 1, f.data(), 100, 100, png::Direction::kInbound, {});
        ring.write(rec);
        auto held = ring.snapshot();  // a "download" in progress
        ASSERT_EQ(held.size(), 1u);
        ring.write(rec);  // rotates: the held segment is unlinked
        ring.write(rec);
        EXPECT_EQ(ring.segments(), 1u);
        const auto data = read_all(held[0].fd, held[0].bytes);  // still readable
        EXPECT_EQ(block_types(data).size(), 3u);                // SHB, IDB, EPB
        ::close(held[0].fd);
    }
    struct stat st{};
    EXPECT_NE(::stat(ring_dir.c_str(), &st), 0) << "the ring's directory is gone";
}

TEST(PcapRing, ClearsLeftoversButNeverWritesIntoAFileThatAppears) {
    TempDir dir;
    const std::string ring_dir = dir.path + "/p";
    ASSERT_EQ(::mkdir(ring_dir.c_str(), 0700), 0);
    auto touch = [&](const std::string& name) {
        const int fd = ::open((ring_dir + "/" + name).c_str(), O_CREAT | O_WRONLY, 0600);
        ASSERT_GE(fd, 0);
        ::close(fd);
    };
    touch("seg-000007.pcapng");  // left by a crashed netd: removed
    touch("notes.txt");          // not ours: left alone
    auto r = PcapRing::open(ring_dir, "hdr", {});
    ASSERT_TRUE(r.ok());
    EXPECT_EQ(run("ls " + ring_dir), "notes.txt\n");
    touch("seg-000001.pcapng");  // appears after open (planted): O_EXCL refuses it
    r.value()->write("data");
    EXPECT_NE(r.value()->error().find("File exists"), std::string::npos) << r.value()->error();
    ::unlink((ring_dir + "/seg-000001.pcapng").c_str());
    ::unlink((ring_dir + "/notes.txt").c_str());
}

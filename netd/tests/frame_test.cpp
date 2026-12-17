#include "ipc/frame.hpp"

#include <gtest/gtest.h>

#include <stdexcept>
#include <string>

namespace ranlab::ipc {
namespace {

TEST(Frame, EncodesBigEndianLength) {
    const std::string f = encode_frame("hi");
    ASSERT_EQ(f.size(), 6U);
    EXPECT_EQ(f.substr(0, 4), std::string("\0\0\0\x02", 4));
    EXPECT_EQ(f.substr(4), "hi");
    const std::string big = encode_frame(std::string(0x010203, 'x'));
    EXPECT_EQ(big.substr(0, 4), std::string("\x00\x01\x02\x03", 4));
}

TEST(Frame, ReaderHandlesByteByByteDelivery) {
    const std::string f = encode_frame(R"({"id":1})");
    FrameReader r;
    std::string out;
    for (std::size_t i = 0; i + 1 < f.size(); ++i) {
        r.feed(&f[i], 1);
        EXPECT_EQ(r.next(out), FrameReader::Next::kNeedMore) << "after byte " << i;
    }
    r.feed(&f.back(), 1);
    ASSERT_EQ(r.next(out), FrameReader::Next::kFrame);
    EXPECT_EQ(out, R"({"id":1})");
    EXPECT_EQ(r.next(out), FrameReader::Next::kNeedMore);
}

TEST(Frame, ReaderSplitsTwoFramesInOneRead) {
    const std::string both = encode_frame("a") + encode_frame("") + encode_frame("bc");
    FrameReader r;
    r.feed(both.data(), both.size());
    std::string out;
    ASSERT_EQ(r.next(out), FrameReader::Next::kFrame);
    EXPECT_EQ(out, "a");
    ASSERT_EQ(r.next(out), FrameReader::Next::kFrame);
    EXPECT_EQ(out, "");
    ASSERT_EQ(r.next(out), FrameReader::Next::kFrame);
    EXPECT_EQ(out, "bc");
    EXPECT_EQ(r.next(out), FrameReader::Next::kNeedMore);
}

TEST(Frame, OversizedLengthIsRejectedBeforeBuffering) {
    FrameReader r;
    const std::string header("\x7f\xff\xff\xff", 4);  // claims 2 GiB
    r.feed(header.data(), header.size());
    std::string out;
    EXPECT_EQ(r.next(out), FrameReader::Next::kTooLarge);
    EXPECT_THROW(encode_frame(std::string(kMaxPayload + 1, 'x')), std::length_error);
}

}  // namespace
}  // namespace ranlab::ipc

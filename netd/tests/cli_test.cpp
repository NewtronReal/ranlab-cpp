#include "cli.hpp"

#include <gtest/gtest.h>

#include "version.hpp"

namespace ranlab::netd {
namespace {

TEST(ParseArgs, NoArgumentsMeansRunWithDefaultSocket) {
    const ParseResult r = parse_args({});
    ASSERT_TRUE(r.ok()) << r.error;
    EXPECT_EQ(r.options.action, Action::kRun);
    EXPECT_EQ(r.options.socket_path, "/run/ranlab/netd.sock");
}

TEST(ParseArgs, VersionAndHelp) {
    EXPECT_EQ(parse_args({"--version"}).options.action, Action::kVersion);
    EXPECT_EQ(parse_args({"-V"}).options.action, Action::kVersion);
    EXPECT_EQ(parse_args({"--help"}).options.action, Action::kHelp);
    EXPECT_EQ(parse_args({"-h"}).options.action, Action::kHelp);
}

TEST(ParseArgs, SocketPath) {
    const ParseResult r = parse_args({"--socket", "/tmp/rl-test.sock"});
    ASSERT_TRUE(r.ok()) << r.error;
    EXPECT_EQ(r.options.socket_path, "/tmp/rl-test.sock");
}

TEST(ParseArgs, SocketWithoutPathIsAnError) {
    EXPECT_FALSE(parse_args({"--socket"}).ok());
    EXPECT_FALSE(parse_args({"--socket", ""}).ok());
}

TEST(ParseArgs, UnknownArgumentIsAnError) {
    const ParseResult r = parse_args({"--frobnicate"});
    EXPECT_FALSE(r.ok());
    EXPECT_NE(r.error.find("--frobnicate"), std::string::npos);
}

TEST(Usage, MentionsEveryOption) {
    const std::string u = usage();
    for (const char* opt : {"--socket", "--version", "--help"}) {
        EXPECT_NE(u.find(opt), std::string::npos) << opt;
    }
}

TEST(Version, IsFilledInByCMake) {
    EXPECT_STRNE(kVersion, "");
    EXPECT_STRNE(kVersion, "@RANLAB_VERSION@");  // configure_file replaced it
}

TEST(ParseArgs, AllowUid) {
    const ParseResult r = parse_args({"--allow-uid", "1001", "--allow-uid", "0"});
    ASSERT_TRUE(r.ok()) << r.error;
    EXPECT_EQ(r.options.allow_uids, (std::vector<unsigned>{1001, 0}));
    for (const char* bad : {"", "-1", "12abc", " 12", "9999999999"}) {
        EXPECT_FALSE(parse_args({"--allow-uid", bad}).ok()) << bad;
    }
    EXPECT_FALSE(parse_args({"--allow-uid"}).ok());
}

}  // namespace
}  // namespace ranlab::netd

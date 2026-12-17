#include <gtest/gtest.h>

#include <chrono>
#include <cstdlib>
#include <cstring>
#include <string>

#include "ranlab/node.hpp"
#include "ranlab/ranlab.h"

namespace {
char* hello(void*, int* ok) {
    *ok = 1;
    return strdup("{}");
}
}  // namespace

TEST(Abi, MissingSocketGivesANoOpHandle) {
    ranlab_node* n = ranlab_connect("/nonexistent/agent.sock", 0);
    ASSERT_NE(n, nullptr);
    EXPECT_EQ(ranlab_enabled(n), 0);
    EXPECT_EQ(ranlab_connected(n), 0);
    EXPECT_EQ(ranlab_wait_connected(n, 10), 0);
    const auto start = std::chrono::steady_clock::now();
    for (int i = 0; i < 100000; ++i) {
        ranlab_stage(n, "boot", RANLAB_OK, nullptr);
        ranlab_metric(n, "m", i, nullptr);
        ranlab_log(n, RANLAB_ERROR, "nobody listens", nullptr);
    }
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::milliseconds(500));
    EXPECT_EQ(ranlab_flush(n, 10), 1);
    EXPECT_EQ(ranlab_dropped(n), 0u);
    ranlab_close(n);
}

TEST(Abi, NullHandleIsSafe) {
    ranlab_stage(nullptr, "x", RANLAB_OK, nullptr);
    ranlab_close(nullptr);
    EXPECT_EQ(ranlab_enabled(nullptr), 0);
    EXPECT_EQ(ranlab_flush(nullptr, 0), 1);
}

TEST(Abi, RegistrationsAreChecked) {
    ranlab_node* n = ranlab_connect("/nonexistent", 0);
    EXPECT_EQ(ranlab_inspector(n, "ok_name", "table", nullptr, nullptr, hello, nullptr), 0);
    EXPECT_EQ(ranlab_inspector(n, "has space", nullptr, nullptr, nullptr, hello, nullptr), -1);
    EXPECT_EQ(ranlab_inspector(n, "x", "chart", nullptr, nullptr, hello, nullptr), -1);
    EXPECT_EQ(ranlab_inspector(n, "x", nullptr, nullptr, nullptr, nullptr, nullptr), -1);
    EXPECT_EQ(ranlab_inspector(n, std::string(65, 'a').c_str(), nullptr, nullptr, nullptr, hello,
                               nullptr),
              -1);
    ranlab_close(n);
}

TEST(Abi, VersionAndEnvironmentDefault) {
    EXPECT_STREQ(ranlab_version(), "0.1.0");
    ::setenv("RANLAB_AGENT_SOCKET", "/nonexistent/from-env.sock", 1);
    ranlab_node* n = ranlab_connect(nullptr, 0);
    EXPECT_EQ(ranlab_enabled(n), 0);
    ranlab_close(n);
    ::unsetenv("RANLAB_AGENT_SOCKET");
}

TEST(CppApi, NoOpNodeAndWatched) {
    auto node = ranlab::connect("/nonexistent");
    EXPECT_FALSE(node.enabled());
    node.stage("boot");
    node.warn("w", {{"k", 1}});
    {
        ranlab::StageSpan span(node, "s");
    }
    {
        // A Watched borrows the node's handle: it must go before the node does.
        ranlab::Watched<std::uint32_t> state{node, "ru_state", 0};
        state = 3;
        EXPECT_EQ(state.get(), 3u);
    }
    EXPECT_TRUE(node.inspector("i", ranlab::Ui::Kv, [] { return ranlab::Json{{"a", 1}}; }));
    ranlab::Node moved = std::move(node);  // move-only ownership
    EXPECT_FALSE(moved.enabled());
}

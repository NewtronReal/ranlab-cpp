// The C++ side of the shared SDK conformance suite (sdk/conformance). Each
// scenario does exactly what sdk/conformance/driver_python.py does; the test
// checks what the agent hub saw. Usage: conformance_driver SCENARIO SOCKET
#include <chrono>
#include <cstdio>
#include <iostream>
#include <stdexcept>
#include <string>
#include <thread>

#include "ranlab/node.hpp"

namespace {

void say(const std::string& line) { std::cout << line << std::endl; }  // endl flushes

std::string wait_line() {
    std::string line;
    std::getline(std::cin, line);
    return line;
}

long long ms_since(std::chrono::steady_clock::time_point t) {
    return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() -
                                                                 t)
        .count();
}

}  // namespace

int main(int argc, char** argv) {
    if (argc != 3) {
        std::fprintf(stderr, "usage: conformance_driver SCENARIO SOCKET\n");
        return 2;
    }
    const std::string scenario = argv[1];
    const char* path = argv[2];

    if (scenario == "noop") {
        auto node = ranlab::connect(path);
        const auto t = std::chrono::steady_clock::now();
        for (int i = 0; i < 10000; ++i) {
            node.stage("boot");
            node.metric("x", i);
            node.error("nobody listens");
        }
        say("enabled " + std::to_string(node.enabled()) + " elapsed_ms " +
            std::to_string(ms_since(t)));
        return 0;
    }
    if (scenario == "mute") {
        auto node = ranlab::connect(path, 10);
        const auto t = std::chrono::steady_clock::now();
        for (int i = 0; i < 10000; ++i) node.metric("x", i);
        const auto elapsed = ms_since(t);
        const bool flushed = node.flush(200);
        say("elapsed_ms " + std::to_string(elapsed) + " dropped " + std::to_string(node.dropped()) +
            " flushed " + std::to_string(flushed));
        std::_Exit(0);  // the mute peer never answers: don't wait in close()
    }

    auto node = ranlab::connect(path, scenario == "drops" ? 10 : 1000);
    if (!node.wait_connected(5000)) {
        say("not connected");
        return 1;
    }
    if (scenario == "reports") {
        node.stage("boot", ranlab::Status::Ok);
        node.metric("ptp_offset_ns", 42.5, {{"port", "fh0"}});
        node.warn("PRACH late", {{"slot", 3}});
        node.event("carrier", {{"cc", 0}});
    } else if (scenario == "loglevel") {
        node.info("filtered");
        node.warn("kept");
        node.error("kept too");
    } else if (scenario == "span") {
        {
            ranlab::StageSpan span(node, "netconf-up");
        }
        try {
            ranlab::StageSpan span(node, "ptp-locked");
            throw std::runtime_error("boom");
        } catch (const std::runtime_error&) {
        }
    } else if (scenario == "drops") {
        say("connected");
        wait_line();  // the hub goes away now
        for (int i = 0; i < 50; ++i) node.metric("m", i);
        say("sent " + std::to_string(node.dropped()));
        wait_line();  // the hub is back
    } else if (scenario == "invoke") {
        node.inspector("state", ranlab::Ui::Kv, [] { return ranlab::Json{{"n", 7}}; });
        node.action(
            "add",
            [](const ranlab::Json& args) {
                return ranlab::Json{{"sum", args.at("x").get<int>() + 1}};
            },
            ranlab::Json{{"type", "object"},
                         {"properties", {{"x", {{"type", "integer"}}}}},
                         {"required", {"x"}}});
        node.inspector("broken", ranlab::Ui::Raw,
                       []() -> ranlab::Json { throw std::runtime_error("boom"); });
        say("ready");
        wait_line();  // until the test is done
    } else if (scenario == "watched") {
        ranlab::Watched<int> state{node, "ru_state", 0, 50};
        for (int v = 1; v <= 100; ++v) state = v;  // a burst: rate-limited, the last value wins
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        state = 7;
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
    } else {
        say("unknown scenario " + scenario);
        return 2;
    }
    node.flush(10000);
    say("done");
    return 0;
}

// A dummy O-DU written against the C++ SDK: walks its stages, keeps a Watched
// cell count, and serves an inspector. Run it against ranlab's agent socket:
//   RANLAB_AGENT_SOCKET=/path/to/agent.sock ./dummy_du
#include <atomic>
#include <chrono>
#include <csignal>
#include <iostream>
#include <mutex>
#include <thread>

#include "ranlab/node.hpp"

namespace {
std::atomic<bool> stop{false};
void on_signal(int) { stop.store(true); }
}  // namespace

int main() {
    std::signal(SIGTERM, on_signal);
    std::signal(SIGINT, on_signal);
    auto node = ranlab::connect();
    std::cout << "dummy-du: ranlab " << (node.enabled() ? "socket found" : "absent (no-op)")
              << std::endl;

    std::mutex mu;  // the inspector runs on the SDK's thread
    int slot = 0;
    node.inspector(
        "scheduler", ranlab::Ui::Kv,
        [&] {
            std::lock_guard<std::mutex> lock(mu);
            return ranlab::Json{{"slot", slot}, {"numerology", 1}, {"prbs", 273}};
        },
        "Scheduler state");

    for (const char* stage : {"boot", "f1-setup", "cell-up"}) {
        ranlab::StageSpan span(node, stage);
        std::this_thread::sleep_for(std::chrono::milliseconds(200));
    }
    {
        ranlab::Watched<int> cells{node, "active_cells", 0};
        cells = 1;
        while (!stop.load()) {
            {
                std::lock_guard<std::mutex> lock(mu);
                slot = (slot + 1) % 20;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
        }
    }
    std::cout << "dummy-du: stopping" << std::endl;
    return 0;
}

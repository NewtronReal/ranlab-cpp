// The C++ core behind the C ABI (ranlab.h). See proto/agent.md for the protocol
// and sdk/python/ranlab/_node.py for the same design in Python.
//
// Threads:
//   caller threads  stage()/metric()/log(): format JSON, push into the lock-free
//                   queue, maybe wake the sender. Never block.
//   sender          owns the socket: connects with backoff, sends hello, writes
//                   batches, heartbeats, watched values.
//   reader          reads frames from the hub (hello_reply is read by the sender
//                   during the handshake); hands invokes to the worker.
//   worker          runs inspector/action callbacks one at a time.
#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <map>
#include <memory>
#include <mutex>
#include <nlohmann/json.hpp>
#include <optional>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "mpmc_queue.hpp"
#include "ranlab/ranlab.h"

namespace {

using Json = nlohmann::json;
using Clock = std::chrono::steady_clock;

constexpr const char* kVersion = "0.1.0";
constexpr const char* kDefaultSocket = "/run/ranlab/agent.sock";
constexpr std::uint32_t kMaxPayload = 1u << 20;
constexpr int kProtocol = 1;
const char* const kStatus[] = {"pending", "running", "ok", "failed"};
const char* const kLevel[] = {"debug", "info", "warn", "error"};

std::optional<Json> parse_json(const char* text, const char* what) {
    if (text == nullptr) return std::nullopt;
    Json j = Json::parse(text, nullptr, /*allow_exceptions=*/false);
    if (j.is_discarded()) {
        static std::atomic<bool> warned{false};
        if (!warned.exchange(true))
            std::fprintf(stderr, "ranlab: ignoring invalid JSON in %s\n", what);
        return std::nullopt;
    }
    return j;
}

bool send_all(int fd, const std::string& bytes) {
    std::size_t off = 0;
    while (off < bytes.size()) {
        const ssize_t n = ::send(fd, bytes.data() + off, bytes.size() - off, MSG_NOSIGNAL);
        if (n < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        off += static_cast<std::size_t>(n);
    }
    return true;
}

bool recv_exact(int fd, char* buf, std::size_t n) {
    std::size_t off = 0;
    while (off < n) {
        const ssize_t got = ::recv(fd, buf + off, n - off, 0);
        if (got == 0) return false;
        if (got < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        off += static_cast<std::size_t>(got);
    }
    return true;
}

std::string frame(const Json& msg) {
    const std::string payload = msg.dump(-1, ' ', false, Json::error_handler_t::replace);
    const std::uint32_t be = htonl(static_cast<std::uint32_t>(payload.size()));
    std::string out(4, '\0');
    std::memcpy(out.data(), &be, 4);
    return out + payload;
}

std::optional<Json> read_frame(int fd) {
    std::uint32_t be = 0;
    if (!recv_exact(fd, reinterpret_cast<char*>(&be), 4)) return std::nullopt;
    const std::uint32_t n = ntohl(be);
    if (n > kMaxPayload) return std::nullopt;
    std::string payload(n, '\0');
    if (!recv_exact(fd, payload.data(), n)) return std::nullopt;
    Json j = Json::parse(payload, nullptr, false);
    if (j.is_discarded() || !j.is_object()) return std::nullopt;
    return j;
}

struct Registration {
    std::string kind;  // "inspector" or "action"
    Json meta;         // name, ui, description, schemas
    ranlab_inspector_fn inspector = nullptr;
    ranlab_action_fn action = nullptr;
    void* user = nullptr;
};

}  // namespace

struct ranlab_watched {
    std::string name;
    std::atomic<double> value{0};
    std::atomic<bool> dirty{false};
    std::atomic<bool> released{false};
    Clock::duration interval{};
    Clock::time_point last_sent{};
};

struct ranlab_node {
    explicit ranlab_node(std::string p, std::size_t queue_size)
        : path(std::move(p)), enabled(!path.empty()), queue(queue_size == 0 ? 1000 : queue_size) {
        // A testing knob shared with the Python SDK (the conformance suite uses it).
        if (const char* hb = std::getenv("RANLAB_SDK_HEARTBEAT_MS"); hb != nullptr && *hb) {
            heartbeat = std::chrono::milliseconds(std::max(10L, std::strtol(hb, nullptr, 10)));
        }
        if (enabled) sender = std::thread([this] { run(); });
    }

    ~ranlab_node() { shutdown(); }

    // ----- reporting (any thread, never blocks) -----
    void put(Json msg) {
        if (!enabled || closing.load(std::memory_order_relaxed)) return;
        const std::size_t dropped = queue.push_drop_oldest(frame(msg));
        if (dropped != 0) {
            drops_since_beat.fetch_add(dropped, std::memory_order_relaxed);
            drops_total.fetch_add(dropped, std::memory_order_relaxed);
        }
        wake();
    }

    void wake() {
        // notify_one doesn't need the mutex. Only bother when the sender sleeps.
        if (sender_waiting.load(std::memory_order_acquire)) cv.notify_one();
    }

    void urgent_put(std::string bytes) {
        {
            std::lock_guard<std::mutex> lock(mu);
            urgent.push_back(std::move(bytes));
        }
        cv.notify_one();
    }

    // ----- registration -----
    int add(Registration reg) {
        const std::string name = reg.meta["name"].get<std::string>();
        bool send_now = false;
        {
            std::lock_guard<std::mutex> lock(mu);
            registry[{reg.kind, name}] = std::move(reg);
            send_now = fd >= 0;
        }
        if (send_now) urgent_put(frame(register_message()));
        return 0;
    }

    // Call without `mu` held.
    Json register_message() {
        Json msg = {
            {"type", "register"}, {"inspectors", Json::array()}, {"actions", Json::array()}};
        std::lock_guard<std::mutex> lock(mu);
        for (const auto& [key, reg] : registry) {
            msg[key.first == "inspector" ? "inspectors" : "actions"].push_back(reg.meta);
        }
        return msg;
    }

    // ----- the sender thread -----
    void run() {
        auto backoff = std::chrono::milliseconds(50);
        bool warned = false;
        while (!closing.load()) {
            const int s = open_session(warned);
            if (s < 0) {
                std::unique_lock<std::mutex> lock(mu);
                cv.wait_for(lock, backoff, [this] { return closing.load(); });
                backoff = std::min(backoff * 2, std::chrono::milliseconds(5000));
                continue;
            }
            backoff = std::chrono::milliseconds(50);
            pump(s);
            {
                std::lock_guard<std::mutex> lock(mu);
                fd = -1;
            }
            connected.store(false);
            ::shutdown(s, SHUT_RDWR);
            if (reader.joinable()) reader.join();
            ::close(s);
            idle_cv.notify_all();
        }
    }

    int open_session(bool& warned) {
        const int s = ::socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
        if (s < 0) return -1;
        sockaddr_un addr{};
        addr.sun_family = AF_UNIX;
        std::strncpy(addr.sun_path, path.c_str(), sizeof(addr.sun_path) - 1);
        timeval tv{5, 0};  // the handshake must not hang forever
        ::setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        if (::connect(s, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
            if ((errno == EACCES || errno == EPERM) && !warned) {
                std::fprintf(stderr, "ranlab: cannot connect to %s: %s; retrying\n", path.c_str(),
                             std::strerror(errno));
                warned = true;
            }
            ::close(s);
            return -1;
        }
        const Json hello = {{"type", "hello"},
                            {"protocol", kProtocol},
                            {"sdk", "cpp"},
                            {"version", kVersion},
                            {"pid", static_cast<int>(::getpid())}};
        std::optional<Json> reply;
        if (send_all(s, frame(hello))) reply = read_frame(s);
        if (!reply || reply->value("type", "") != "hello_reply") {
            ::close(s);
            return -1;
        }
        timeval none{0, 0};
        ::setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &none, sizeof(none));
        const std::string level = reply->value("logLevel", "info");
        for (int i = 0; i < 4; ++i) {
            if (level == kLevel[i]) log_level.store(i);
        }
        bool has_registrations = false;
        {
            std::lock_guard<std::mutex> lock(mu);
            fd = s;
            has_registrations = !registry.empty();
        }
        if (has_registrations) {  // a new session: the hub knows nothing yet
            std::string reg = frame(register_message());
            std::lock_guard<std::mutex> lock(mu);
            urgent.push_front(std::move(reg));
        }
        dead.store(false);  // the previous session's reader is joined: nothing can set it now
        connected.store(true);
        reader = std::thread([this, s] { read_loop(s); });
        return s;
    }

    void pump(int s) {
        auto next_beat = Clock::now() + heartbeat;
        for (;;) {
            std::string batch;
            std::size_t reports = 0;
            {
                std::unique_lock<std::mutex> lock(mu);
                sender_waiting.store(true, std::memory_order_release);
                // 50 ms at most: watched values are checked on every pass.
                cv.wait_for(lock, std::chrono::milliseconds(50), [&] {
                    return closing.load() || dead.load() || !urgent.empty() ||
                           queue.size_approx() > 0 || drops_since_beat.load() > 0;
                });
                sender_waiting.store(false, std::memory_order_relaxed);
                if (dead.load()) return;
                if (closing.load() && urgent.empty() && queue.size_approx() == 0) return;
                // Mark "sending" before taking anything out, so flush() never sees an
                // empty queue while a batch is still on its way.
                inflight.store(1);
                for (auto& u : urgent) batch += u;
                urgent.clear();
            }
            std::string item;
            while (queue.try_pop(item)) {
                batch += item;
                ++reports;
            }
            collect_watched(batch);
            // Drops go out with the next batch, not only on the 10 s beat: a node that
            // flushes and exits must not take its losses with it.
            if (Clock::now() >= next_beat || drops_since_beat.load() > 0) {
                const auto drops = drops_since_beat.exchange(0);
                batch += frame({{"type", "heartbeat"}, {"drops", drops}});
                next_beat = Clock::now() + heartbeat;
            }
            if (!batch.empty() && !send_all(s, batch)) {
                // The messages in this batch are lost with the connection: count them.
                drops_since_beat.fetch_add(reports);
                drops_total.fetch_add(reports);
                inflight.store(0);
                idle_cv.notify_all();
                return;
            }
            inflight.store(0);
            idle_cv.notify_all();
        }
    }

    void collect_watched(std::string& batch) {
        std::lock_guard<std::mutex> lock(watched_mu);
        const auto now = Clock::now();
        for (auto it = watched.begin(); it != watched.end();) {
            auto& w = **it;
            if (w.released.load()) {
                it = watched.erase(it);
                continue;
            }
            if (w.dirty.load(std::memory_order_acquire) && now - w.last_sent >= w.interval) {
                w.dirty.store(false, std::memory_order_relaxed);
                w.last_sent = now;
                batch += frame({{"type", "metric"}, {"name", w.name}, {"value", w.value.load()}});
            }
            ++it;
        }
    }

    // ----- the reader thread -----
    void read_loop(int s) {
        while (auto msg = read_frame(s)) {
            const std::string type = msg->value("type", "");
            if (type == "invoke") {
                {
                    std::lock_guard<std::mutex> lock(work_mu);
                    work.push_back(std::move(*msg));
                    if (!worker.joinable()) worker = std::thread([this] { work_loop(); });
                }
                work_cv.notify_one();
            } else if (type == "error") {
                std::fprintf(stderr, "ranlab: hub error %s: %s\n", msg->value("code", "").c_str(),
                             msg->value("message", "").c_str());
            }
        }
        dead.store(true);
        cv.notify_all();
    }

    // ----- the worker thread -----
    void work_loop() {
        for (;;) {
            Json msg;
            {
                std::unique_lock<std::mutex> lock(work_mu);
                work_cv.wait(lock, [this] { return closing.load() || !work.empty(); });
                if (work.empty()) return;
                msg = std::move(work.front());
                work.pop_front();
            }
            urgent_put(frame(run_call(msg)));
        }
    }

    Json run_call(const Json& msg) {
        Json result = {{"type", "result"}, {"id", msg.value("id", 0)}, {"ok", false}};
        Registration reg;
        {
            std::lock_guard<std::mutex> lock(mu);
            auto it = registry.find({msg.value("kind", ""), msg.value("name", "")});
            if (it == registry.end()) {
                result["error"] =
                    "LookupError: no " + msg.value("kind", "") + " named " + msg.value("name", "");
                return result;
            }
            reg = it->second;
        }
        int ok = 0;
        char* out = nullptr;
        if (reg.kind == "inspector") {
            out = reg.inspector(reg.user, &ok);
        } else {
            const std::string args = msg.contains("args") ? msg["args"].dump() : "{}";
            out = reg.action(args.c_str(), reg.user, &ok);
        }
        if (out == nullptr) {
            result["error"] = "the callback returned NULL";
            return result;
        }
        const std::string text(out);
        std::free(out);
        if (!ok) {
            result["error"] = text;
            return result;
        }
        Json value = Json::parse(text, nullptr, false);
        if (value.is_discarded()) {
            result["error"] = "the callback returned invalid JSON";
            return result;
        }
        result["ok"] = true;
        result["result"] = std::move(value);
        return result;
    }

    // ----- flush / close -----
    bool flush(int timeout_ms) {
        if (!enabled) return true;
        const auto deadline = Clock::now() + std::chrono::milliseconds(timeout_ms);
        std::unique_lock<std::mutex> lock(mu);
        for (;;) {
            if (urgent.empty() && queue.size_approx() == 0 && inflight.load() == 0 &&
                drops_since_beat.load() == 0) {
                return true;
            }
            if (Clock::now() >= deadline) return false;
            cv.notify_one();
            // Short waits: the sender signals idle_cv without holding `mu`.
            idle_cv.wait_until(lock,
                               std::min(deadline, Clock::now() + std::chrono::milliseconds(20)));
        }
    }

    void shutdown() {
        if (!enabled || closing.exchange(true)) return;
        cv.notify_all();
        {
            std::lock_guard<std::mutex> lock(mu);
            if (fd >= 0) ::shutdown(fd, SHUT_RDWR);
        }
        if (sender.joinable()) sender.join();
        {
            std::lock_guard<std::mutex> lock(work_mu);  // no wakeup lost between check and wait
        }
        work_cv.notify_all();
        if (worker.joinable()) worker.join();
    }

    const std::string path;
    const bool enabled;
    ranlab::detail::MpmcQueue<std::string> queue;
    std::chrono::milliseconds heartbeat{10000};

    std::atomic<bool> closing{false};
    std::atomic<bool> connected{false};
    std::atomic<bool> dead{false};
    std::atomic<bool> sender_waiting{false};
    std::atomic<int> log_level{1};
    std::atomic<std::uint64_t> drops_since_beat{0};
    std::atomic<std::uint64_t> drops_total{0};
    std::atomic<std::size_t> inflight{0};

    std::mutex mu;  // fd, urgent, registry
    std::condition_variable cv;
    std::condition_variable idle_cv;
    int fd = -1;
    std::deque<std::string> urgent;
    std::map<std::pair<std::string, std::string>, Registration> registry;

    std::mutex watched_mu;
    std::vector<std::shared_ptr<ranlab_watched>> watched;

    std::mutex work_mu;
    std::condition_variable work_cv;
    std::deque<Json> work;

    std::thread sender, reader, worker;
};

namespace {

bool valid_name(const char* name) {
    if (name == nullptr || *name == '\0' || std::strlen(name) > 64) return false;
    for (const char* p = name; *p != '\0'; ++p) {
        const char c = *p;
        if (!(std::isalnum(static_cast<unsigned char>(c)) || c == '_' || c == '.' || c == ':' ||
              c == '-')) {
            return false;
        }
    }
    return true;
}

bool valid_ui(const char* ui) {
    if (ui == nullptr) return true;
    for (const char* u : {"table", "kv", "timeseries", "json", "log"}) {
        if (std::strcmp(ui, u) == 0) return true;
    }
    return false;
}

Json meta_for(const char* name, const char* ui, const char* description, const char* schema_key,
              const char* schema_json) {
    Json meta = {{"name", name}, {"ui", ui != nullptr ? ui : "json"}};
    if (description != nullptr && *description != '\0') meta["description"] = description;
    if (auto schema = parse_json(schema_json, schema_key)) meta[schema_key] = *schema;
    return meta;
}

}  // namespace

extern "C" {

ranlab_node* ranlab_connect(const char* socket_path, size_t queue_size) {
    std::string p;
    if (socket_path != nullptr) {
        p = socket_path;
    } else if (const char* env = std::getenv("RANLAB_AGENT_SOCKET"); env != nullptr && *env) {
        p = env;
    } else {
        p = kDefaultSocket;
    }
    if (::access(p.c_str(), F_OK) != 0) p.clear();  // no socket: no-op handle
    try {
        return new ranlab_node(p, queue_size);
    } catch (...) {
        return nullptr;
    }
}

void ranlab_close(ranlab_node* node) {
    if (node == nullptr) return;
    node->flush(2000);
    delete node;
}

int ranlab_enabled(const ranlab_node* node) { return node != nullptr && node->enabled; }
int ranlab_connected(const ranlab_node* node) { return node != nullptr && node->connected.load(); }

int ranlab_wait_connected(ranlab_node* node, int timeout_ms) {
    if (node == nullptr || !node->enabled) return 0;
    const auto deadline = Clock::now() + std::chrono::milliseconds(timeout_ms);
    while (!node->connected.load()) {
        if (Clock::now() >= deadline) return 0;
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    return 1;
}

int ranlab_flush(ranlab_node* node, int timeout_ms) {
    return node == nullptr ? 1 : node->flush(timeout_ms) ? 1 : 0;
}

uint64_t ranlab_dropped(const ranlab_node* node) {
    return node == nullptr ? 0 : node->drops_total.load();
}

ranlab_level ranlab_log_level(const ranlab_node* node) {
    return node == nullptr ? RANLAB_INFO : static_cast<ranlab_level>(node->log_level.load());
}

void ranlab_stage(ranlab_node* node, const char* name, ranlab_status status,
                  const char* detail_json) {
    if (node == nullptr || !node->enabled || name == nullptr) return;
    const int s = std::clamp(static_cast<int>(status), 0, 3);
    Json msg = {{"type", "stage"}, {"name", name}, {"status", kStatus[s]}};
    if (auto detail = parse_json(detail_json, "stage detail"); detail && detail->is_object()) {
        msg["detail"] = *detail;
    }
    node->put(std::move(msg));
}

void ranlab_metric(ranlab_node* node, const char* name, double value, const char* labels_json) {
    if (node == nullptr || !node->enabled || name == nullptr) return;
    Json msg = {{"type", "metric"}, {"name", name}, {"value", value}};
    if (auto labels = parse_json(labels_json, "metric labels"); labels && labels->is_object()) {
        msg["labels"] = *labels;
    }
    node->put(std::move(msg));
}

void ranlab_log(ranlab_node* node, ranlab_level level, const char* message,
                const char* fields_json) {
    if (node == nullptr || !node->enabled || message == nullptr) return;
    const int l = std::clamp(static_cast<int>(level), 0, 3);
    if (l < node->log_level.load(std::memory_order_relaxed)) return;  // filtered in the node
    Json msg = {{"type", "log"}, {"level", kLevel[l]}, {"message", message}};
    if (auto fields = parse_json(fields_json, "log fields"); fields && fields->is_object()) {
        msg["fields"] = *fields;
    }
    node->put(std::move(msg));
}

void ranlab_event(ranlab_node* node, const char* name, const char* data_json) {
    if (node == nullptr || !node->enabled || name == nullptr) return;
    Json msg = {{"type", "event"}, {"name", name}};
    if (auto data = parse_json(data_json, "event data"); data && data->is_object()) {
        msg["data"] = *data;
    }
    node->put(std::move(msg));
}

int ranlab_inspector(ranlab_node* node, const char* name, const char* ui, const char* description,
                     const char* output_schema_json, ranlab_inspector_fn fn, void* user) {
    if (node == nullptr || fn == nullptr || !valid_name(name) || !valid_ui(ui)) return -1;
    Registration reg;
    reg.kind = "inspector";
    reg.meta = meta_for(name, ui, description, "outputSchema", output_schema_json);
    reg.inspector = fn;
    reg.user = user;
    return node->add(std::move(reg));
}

int ranlab_action(ranlab_node* node, const char* name, const char* ui, const char* description,
                  const char* input_schema_json, ranlab_action_fn fn, void* user) {
    if (node == nullptr || fn == nullptr || !valid_name(name) || !valid_ui(ui)) return -1;
    Registration reg;
    reg.kind = "action";
    reg.meta = meta_for(name, ui, description, "inputSchema", input_schema_json);
    reg.action = fn;
    reg.user = user;
    return node->add(std::move(reg));
}

ranlab_watched* ranlab_watch(ranlab_node* node, const char* name, double initial,
                             int min_interval_ms) {
    if (node == nullptr || name == nullptr) return nullptr;
    // The node owns it (its list); the caller borrows the pointer until
    // ranlab_watch_free() or ranlab_close(), whichever comes first.
    auto w = std::make_shared<ranlab_watched>();
    w->name = name;
    w->value.store(initial);
    w->dirty.store(true);  // report the initial value once
    w->interval = std::chrono::milliseconds(std::max(0, min_interval_ms));
    std::lock_guard<std::mutex> lock(node->watched_mu);
    node->watched.push_back(w);
    return w.get();
}

void ranlab_watch_set(ranlab_watched* w, double value) {
    if (w == nullptr) return;
    if (w->value.exchange(value, std::memory_order_relaxed) != value) {
        w->dirty.store(true, std::memory_order_release);
    }
}

void ranlab_watch_free(ranlab_watched* w) {
    if (w != nullptr) w->released.store(true);
}

const char* ranlab_version(void) { return kVersion; }

}  // extern "C"

// ranlab node SDK: the C++17 API, header-only on top of the C ABI (ranlab.h).
//
//   auto node = ranlab::connect();          // a no-op handle without a controller
//   node.stage("boot", ranlab::Status::Ok);
//   {
//     ranlab::StageSpan span(node, "netconf-up");  // running ... ok, or failed
//     start_netconf();                              // if this throws
//   }
//   node.inspector("prb_map", ranlab::Ui::Table, [&] { return ranlab::Json::array(); });
//   ranlab::Watched<uint32_t> ru_state{node, "ru_state", 0};
//   ru_state = 3;                                   // pushed (rate-limited) on change
//
// Everything that reports is safe to call from any thread and never blocks.
#pragma once

#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <functional>
#include <list>
#include <map>
#include <memory>
#include <nlohmann/json.hpp>
#include <string>
#include <type_traits>
#include <typeinfo>
#include <utility>

#include "ranlab/ranlab.h"

namespace ranlab {

using Json = nlohmann::json;

enum class Status {
    Pending = RANLAB_PENDING,
    Running = RANLAB_RUNNING,
    Ok = RANLAB_OK,
    Failed = RANLAB_FAILED
};
enum class Level {
    Debug = RANLAB_DEBUG,
    Info = RANLAB_INFO,
    Warn = RANLAB_WARN,
    Error = RANLAB_ERROR
};
enum class Ui { Table, Kv, Timeseries, Raw, Log };  // Raw: shown as plain JSON ("json")

inline const char* ui_name(Ui ui) {
    switch (ui) {
        case Ui::Table:
            return "table";
        case Ui::Kv:
            return "kv";
        case Ui::Timeseries:
            return "timeseries";
        case Ui::Log:
            return "log";
        case Ui::Raw:
            break;
    }
    return "json";
}

namespace detail {
// A malloc'd copy, because the C ABI frees results with free().
inline char* c_string(const std::string& s) {
    char* out = static_cast<char*>(std::malloc(s.size() + 1));
    if (out != nullptr) std::memcpy(out, s.c_str(), s.size() + 1);
    return out;
}
inline std::string describe(const std::exception& e) {
    return std::string("exception: ") + e.what();
}
inline const char* or_null(const std::string& s) { return s.empty() ? nullptr : s.c_str(); }
}  // namespace detail

class Node {
  public:
    Node() = default;
    explicit Node(ranlab_node* handle) : h_(handle) {}
    Node(const Node&) = delete;  // one owner: the handle is closed exactly once
    Node& operator=(const Node&) = delete;
    Node(Node&& other) noexcept { swap(other); }
    Node& operator=(Node&& other) noexcept {
        Node tmp(std::move(other));
        swap(tmp);
        return *this;
    }
    ~Node() { close(); }

    // Flushes, disconnects and frees. Also done by the destructor.
    void close() {
        if (h_ != nullptr) {
            ranlab_close(h_);
            h_ = nullptr;
        }
    }

    bool enabled() const { return ranlab_enabled(h_) != 0; }
    bool connected() const { return ranlab_connected(h_) != 0; }
    bool wait_connected(int timeout_ms) { return ranlab_wait_connected(h_, timeout_ms) != 0; }
    bool flush(int timeout_ms = 5000) { return ranlab_flush(h_, timeout_ms) != 0; }
    std::uint64_t dropped() const { return ranlab_dropped(h_); }
    Level log_level() const { return static_cast<Level>(ranlab_log_level(h_)); }
    ranlab_node* handle() const { return h_; }

    void stage(const std::string& name, Status status = Status::Ok, const Json& detail = nullptr) {
        const std::string d = detail.is_null() ? std::string() : detail.dump();
        ranlab_stage(h_, name.c_str(), static_cast<ranlab_status>(status), detail::or_null(d));
    }

    void metric(const std::string& name, double value,
                const std::map<std::string, std::string>& labels = {}) {
        const std::string l = labels.empty() ? std::string() : Json(labels).dump();
        ranlab_metric(h_, name.c_str(), value, detail::or_null(l));
    }

    void log(Level level, const std::string& message, const Json& fields = nullptr) {
        if (static_cast<int>(level) < static_cast<int>(log_level())) return;  // skip the formatting
        const std::string f = fields.is_null() ? std::string() : fields.dump();
        ranlab_log(h_, static_cast<ranlab_level>(level), message.c_str(), detail::or_null(f));
    }
    void debug(const std::string& m, const Json& f = nullptr) { log(Level::Debug, m, f); }
    void info(const std::string& m, const Json& f = nullptr) { log(Level::Info, m, f); }
    void warn(const std::string& m, const Json& f = nullptr) { log(Level::Warn, m, f); }
    void error(const std::string& m, const Json& f = nullptr) { log(Level::Error, m, f); }

    void event(const std::string& name, const Json& data = nullptr) {
        const std::string d = data.is_null() ? std::string() : data.dump();
        ranlab_event(h_, name.c_str(), detail::or_null(d));
    }

    // An inspector: called (on the SDK's worker thread) when the controller asks.
    // Make what it reads thread-safe. An exception becomes the call's error.
    bool inspector(const std::string& name, Ui ui, std::function<Json()> fn,
                   const std::string& description = "", const Json& output_schema = nullptr) {
        auto& slot = inspectors_.emplace_back(std::move(fn));  // std::list: the address is stable
        const std::string schema = output_schema.is_null() ? std::string() : output_schema.dump();
        return ranlab_inspector(h_, name.c_str(), ui_name(ui), detail::or_null(description),
                                detail::or_null(schema), &Node::call_inspector, &slot) == 0;
    }

    // An action: called with the arguments, which the controller has already
    // checked against input_schema.
    bool action(const std::string& name, std::function<Json(const Json&)> fn,
                const Json& input_schema = nullptr, Ui ui = Ui::Raw,
                const std::string& description = "") {
        auto& slot = actions_.emplace_back(std::move(fn));
        const std::string schema = input_schema.is_null() ? std::string() : input_schema.dump();
        return ranlab_action(h_, name.c_str(), ui_name(ui), detail::or_null(description),
                             detail::or_null(schema), &Node::call_action, &slot) == 0;
    }

  private:
    // Trampolines: plain functions with the C signature that find the C++ callable
    // through the `user` pointer. No exception may cross into C.
    static char* call_inspector(void* user, int* ok) {
        try {
            const Json value = (*static_cast<std::function<Json()>*>(user))();
            *ok = 1;
            return detail::c_string(value.dump());
        } catch (const std::exception& e) {
            *ok = 0;
            return detail::c_string(detail::describe(e));
        } catch (...) {
            *ok = 0;
            return detail::c_string("unknown exception");
        }
    }

    static char* call_action(const char* args, void* user, int* ok) {
        try {
            const Json parsed = Json::parse(args != nullptr ? args : "{}");
            const Json value = (*static_cast<std::function<Json(const Json&)>*>(user))(parsed);
            *ok = 1;
            return detail::c_string(value.dump());
        } catch (const std::exception& e) {
            *ok = 0;
            return detail::c_string(detail::describe(e));
        } catch (...) {
            *ok = 0;
            return detail::c_string("unknown exception");
        }
    }

    void swap(Node& o) noexcept {
        std::swap(h_, o.h_);
        inspectors_.swap(o.inspectors_);
        actions_.swap(o.actions_);
    }

    ranlab_node* h_ = nullptr;
    std::list<std::function<Json()>> inspectors_;
    std::list<std::function<Json(const Json&)>> actions_;
};

inline Node connect(const char* socket_path = nullptr, std::size_t queue_size = 1000) {
    return Node(ranlab_connect(socket_path, queue_size));
}

// RAII for a stage: "running" now; "ok" when the scope ends normally, "failed"
// when it ends because an exception is propagating (std::uncaught_exceptions).
class StageSpan {
  public:
    StageSpan(Node& node, std::string name)
        : node_(node), name_(std::move(name)), exceptions_(std::uncaught_exceptions()) {
        node_.stage(name_, Status::Running);
    }
    StageSpan(const StageSpan&) = delete;
    StageSpan& operator=(const StageSpan&) = delete;
    ~StageSpan() {
        if (std::uncaught_exceptions() > exceptions_) {
            node_.stage(name_, Status::Failed, Json{{"error", "an exception left the stage"}});
        } else {
            node_.stage(name_, Status::Ok);
        }
    }

  private:
    Node& node_;
    std::string name_;
    int exceptions_;
};

// A number that reports itself as a metric whenever it changes (at most once per
// min_interval_ms; the latest value wins). Assigning is lock-free and RT-safe.
template <class T>
class Watched {
    static_assert(std::is_arithmetic<T>::value || std::is_enum<T>::value,
                  "Watched<T> reports a number: T must be arithmetic or an enum");

  public:
    Watched(Node& node, const std::string& name, T initial, int min_interval_ms = 100)
        : value_(initial),
          w_(ranlab_watch(node.handle(), name.c_str(), to_double(initial), min_interval_ms)) {}
    Watched(const Watched&) = delete;
    Watched& operator=(const Watched&) = delete;
    ~Watched() { ranlab_watch_free(w_); }  // destroy before the Node (declare it after)

    Watched& operator=(T v) {
        value_ = v;
        ranlab_watch_set(w_, to_double(v));
        return *this;
    }
    T get() const { return value_; }
    operator T() const { return value_; }  // NOLINT(google-explicit-constructor)

  private:
    static double to_double(T v) {
        if constexpr (std::is_enum<T>::value) {
            return static_cast<double>(static_cast<std::underlying_type_t<T>>(v));
        } else {
            return static_cast<double>(v);
        }
    }
    T value_;
    ranlab_watched* w_;
};

}  // namespace ranlab

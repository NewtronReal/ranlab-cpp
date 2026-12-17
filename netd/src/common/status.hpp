// Errors as values: Status (success or an error) and Result<T> (a value or an error).
//
// netd reports failures to ranlab-api over a socket, so errors need to be data with
// a code and readable text, not exceptions that unwind across the request loop.
// C++23 has std::expected for this; we are on C++17, so this is a small version.
#pragma once

#include <cstring>
#include <string>
#include <utility>
#include <variant>

namespace ranlab {

class Status {
  public:
    // Success.
    Status() = default;

    // An error. `code` is an errno value (ENOENT, EPERM, ...); `context` says what
    // was being attempted; `detail` is optional extra text (e.g. the kernel's message).
    static Status error(int code, std::string context, std::string detail = {}) {
        Status s;
        s.code_ = code == 0 ? -1 : code;
        s.context_ = std::move(context);
        s.detail_ = std::move(detail);
        return s;
    }

    bool ok() const { return code_ == 0; }
    int code() const { return code_; }

    // "create bridge rlbr-1a2b3c4d: File exists (kernel: ...)"
    std::string message() const {
        if (ok()) return "ok";
        std::string m = context_ + ": " + (code_ > 0 ? std::strerror(code_) : "error");
        if (!detail_.empty()) m += " (" + detail_ + ")";
        return m;
    }

  private:
    int code_ = 0;
    std::string context_;
    std::string detail_;
};

template <typename T>
class Result {
  public:
    Result(T value) : v_(std::move(value)) {}       // NOLINT: implicit on purpose
    Result(Status error) : v_(std::move(error)) {}  // NOLINT: implicit on purpose

    bool ok() const { return std::holds_alternative<T>(v_); }
    const T& value() const& { return std::get<T>(v_); }
    T& value() & { return std::get<T>(v_); }
    T&& value() && { return std::get<T>(std::move(v_)); }
    // The error; Status() (success) when ok().
    Status status() const { return ok() ? Status() : std::get<Status>(v_); }

  private:
    std::variant<T, Status> v_;
};

}  // namespace ranlab

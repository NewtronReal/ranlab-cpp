// A NETLINK_ROUTE socket that sends one request at a time and waits for the ACK.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <string>

#include "common/status.hpp"
#include "netlink/message.hpp"

namespace ranlab::netlink {

class Socket {
  public:
    // Opens and binds a rtnetlink socket in the calling thread's network namespace.
    // Extended ACKs are turned on, so kernel errors arrive with readable text.
    static Result<Socket> open();

    // RAII: the file descriptor is closed exactly once. Movable, not copyable.
    ~Socket();
    Socket(Socket&& other) noexcept;
    Socket& operator=(Socket&& other) noexcept;
    Socket(const Socket&) = delete;
    Socket& operator=(const Socket&) = delete;

    // Sends `msg` (which must carry NLM_F_ACK) and waits for the kernel's answer.
    // `what` describes the operation for error messages.
    Status request(Message& msg, const std::string& what);

    // Sends a dump request (NLM_F_DUMP is added) and calls `on_message` with each
    // reply message (header included) until the kernel sends NLMSG_DONE.
    using OnMessage = std::function<void(const std::uint8_t* msg, std::size_t len)>;
    Status dump(Message& msg, const std::string& what, const OnMessage& on_message);

    int fd() const { return fd_; }

  private:
    explicit Socket(int fd) : fd_(fd) {}
    Status transact(Message& msg, const std::string& what, const OnMessage* on_message);
    int fd_ = -1;
    std::uint32_t seq_ = 0;
};

}  // namespace ranlab::netlink

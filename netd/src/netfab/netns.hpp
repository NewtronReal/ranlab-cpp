// Network namespace handles.
//
// A network namespace is identified by a file: /proc/<pid>/ns/net for a process
// (a container), or /run/netns/<name> for one created with `ip netns add`. Holding
// that file open keeps the namespace alive and lets us enter it with setns(2).
#pragma once

#include <sys/types.h>

#include <string>

#include "common/status.hpp"
#include "netlink/socket.hpp"

namespace ranlab::netfab {

class Netns {
  public:
    // The namespace of a running process, e.g. a container's PID from Docker.
    static Result<Netns> from_pid(pid_t pid);
    // A namespace file, e.g. /run/netns/a or /proc/self/ns/net.
    static Result<Netns> from_path(const std::string& path);
    // The calling thread's current namespace.
    static Result<Netns> current();

    ~Netns();
    Netns(Netns&& other) noexcept;
    Netns& operator=(Netns&& other) noexcept;
    Netns(const Netns&) = delete;
    Netns& operator=(const Netns&) = delete;

    int fd() const { return fd_; }

  private:
    explicit Netns(int fd) : fd_(fd) {}
    int fd_ = -1;
};

// Opens a netlink socket that lives in `ns`.
//
// A netlink socket belongs to the namespace it was created in, for its whole life.
// So we switch this thread into `ns` with setns(2), create the socket, and switch
// back. setns affects only the calling thread, which is why this is safe in a
// multi-threaded daemon, as long as the thread is not interrupted in between. If
// switching back fails the thread would be stranded in the wrong namespace, so the
// process aborts rather than continue with a wrong view of the network.
Result<netlink::Socket> open_socket_in(const Netns& ns);

}  // namespace ranlab::netfab

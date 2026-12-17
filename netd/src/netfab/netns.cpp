#include "netfab/netns.hpp"

#include <fcntl.h>
#include <sched.h>
#include <unistd.h>

#include <cerrno>
#include <cstdio>
#include <cstdlib>

namespace ranlab::netfab {

Result<Netns> Netns::from_path(const std::string& path) {
    const int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) return Status::error(errno, "open network namespace " + path);
    return Netns(fd);
}

Result<Netns> Netns::from_pid(pid_t pid) {
    if (pid <= 0) return Status::error(EINVAL, "network namespace of pid " + std::to_string(pid));
    return from_path("/proc/" + std::to_string(pid) + "/ns/net");
}

Result<Netns> Netns::current() {
    // thread-self, not self: namespaces are per thread, and this thread is what matters.
    return from_path("/proc/thread-self/ns/net");
}

Netns::~Netns() {
    if (fd_ >= 0) ::close(fd_);
}

Netns::Netns(Netns&& other) noexcept : fd_(other.fd_) { other.fd_ = -1; }

Netns& Netns::operator=(Netns&& other) noexcept {
    if (this != &other) {
        if (fd_ >= 0) ::close(fd_);
        fd_ = other.fd_;
        other.fd_ = -1;
    }
    return *this;
}

Result<netlink::Socket> open_socket_in(const Netns& ns) {
    auto home = Netns::current();
    if (!home.ok()) return home.status();
    if (::setns(ns.fd(), CLONE_NEWNET) < 0) return Status::error(errno, "enter network namespace");
    auto sock = netlink::Socket::open();  // created inside ns, stays bound to it
    if (::setns(home.value().fd(), CLONE_NEWNET) < 0) {
        std::perror("ranlab-netd: cannot return to the original network namespace");
        std::abort();
    }
    return sock;
}

}  // namespace ranlab::netfab

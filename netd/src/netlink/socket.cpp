#include "netlink/socket.hpp"

#include <linux/netlink.h>
#include <linux/rtnetlink.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cerrno>
#include <cstring>
#include <ctime>
#include <vector>

namespace ranlab::netlink {
namespace {

// Reads a trivially copyable struct from a byte buffer without aliasing UB.
template <typename T>
T read_at(const std::uint8_t* p) {
    T v;
    std::memcpy(&v, p, sizeof v);
    return v;
}

// Pulls NLMSGERR_ATTR_MSG (the kernel's error text) out of an extended ACK.
// Layout with NETLINK_CAP_ACK: nlmsghdr | nlmsgerr (error + the request's header
// only) | attributes, when the ACK's flags include NLM_F_ACK_TLVS.
std::string ext_ack_message(const std::uint8_t* msg, std::size_t len) {
    const auto hdr = read_at<nlmsghdr>(msg);
    if (!(hdr.nlmsg_flags & NLM_F_ACK_TLVS)) return {};
    std::size_t off = align4(sizeof(nlmsghdr)) + align4(sizeof(nlmsgerr));
    while (off + sizeof(rtattr) <= len) {
        const auto a = read_at<rtattr>(msg + off);
        if (a.rta_len < sizeof(rtattr) || off + a.rta_len > len) break;
        if (a.rta_type == NLMSGERR_ATTR_MSG) {
            const auto* s = reinterpret_cast<const char*>(msg + off + sizeof(rtattr));
            return std::string(s, strnlen(s, a.rta_len - sizeof(rtattr)));
        }
        off += align4(a.rta_len);
    }
    return {};
}

}  // namespace

Result<Socket> Socket::open() {
    const int fd = ::socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC, NETLINK_ROUTE);
    if (fd < 0) return Status::error(errno, "open netlink socket");
    Socket s(fd);
    const int one = 1;
    // Best effort: older kernels lack these; requests still work without them.
    ::setsockopt(fd, SOL_NETLINK, NETLINK_EXT_ACK, &one, sizeof one);
    ::setsockopt(fd, SOL_NETLINK, NETLINK_CAP_ACK, &one, sizeof one);
    sockaddr_nl local{};
    local.nl_family = AF_NETLINK;  // nl_pid 0: the kernel assigns our port id
    if (::bind(fd, reinterpret_cast<const sockaddr*>(&local), sizeof local) < 0) {
        return Status::error(errno, "bind netlink socket");
    }
    // Start sequence numbers somewhere arbitrary so stale replies are easy to spot.
    s.seq_ = static_cast<std::uint32_t>(::time(nullptr));
    return s;
}

Socket::~Socket() {
    if (fd_ >= 0) ::close(fd_);
}

Socket::Socket(Socket&& other) noexcept : fd_(other.fd_), seq_(other.seq_) { other.fd_ = -1; }

Socket& Socket::operator=(Socket&& other) noexcept {
    if (this != &other) {
        if (fd_ >= 0) ::close(fd_);
        fd_ = other.fd_;
        seq_ = other.seq_;
        other.fd_ = -1;
    }
    return *this;
}

Status Socket::request(Message& msg, const std::string& what) {
    return transact(msg, what, nullptr);
}

Status Socket::dump(Message& msg, const std::string& what, const OnMessage& on_message) {
    msg.add_flags(NLM_F_DUMP);
    return transact(msg, what, &on_message);
}

// Sends one message and reads replies until the transaction ends: for a request,
// at its ACK (NLMSG_ERROR); for a dump, at NLMSG_DONE (or an NLMSG_ERROR).
Status Socket::transact(Message& msg, const std::string& what, const OnMessage* on_message) {
    const std::uint32_t seq = ++seq_;
    const auto& bytes = msg.finish(seq);
    sockaddr_nl kernel{};
    kernel.nl_family = AF_NETLINK;  // nl_pid 0 = the kernel
    if (::sendto(fd_, bytes.data(), bytes.size(), 0, reinterpret_cast<const sockaddr*>(&kernel),
                 sizeof kernel) < 0) {
        return Status::error(errno, what + ": send");
    }

    // Dumps arrive in datagrams of up to a page or 32 KiB; 64 KiB covers both on
    // 4 KiB and 16 KiB page kernels. A shorter buffer would silently truncate.
    std::vector<std::uint8_t> buf(65536);
    for (;;) {
        const ssize_t n = ::recv(fd_, buf.data(), buf.size(), 0);
        if (n < 0) {
            if (errno == EINTR) continue;
            return Status::error(errno, what + ": receive");
        }
        auto left = static_cast<std::size_t>(n);
        const std::uint8_t* p = buf.data();
        // One datagram can hold several messages; walk them.
        while (left >= sizeof(nlmsghdr)) {
            const auto hdr = read_at<nlmsghdr>(p);
            if (hdr.nlmsg_len < sizeof(nlmsghdr) || hdr.nlmsg_len > left) {
                return Status::error(EBADMSG, what + ": malformed reply");
            }
            if (hdr.nlmsg_seq == seq) {
                if (hdr.nlmsg_type == NLMSG_ERROR) {
                    // An ACK is an NLMSG_ERROR whose error is 0; otherwise it is -errno.
                    const auto err = read_at<nlmsgerr>(p + align4(sizeof(nlmsghdr)));
                    if (err.error == 0) return Status();
                    return Status::error(-err.error, what, ext_ack_message(p, hdr.nlmsg_len));
                }
                if (hdr.nlmsg_type == NLMSG_DONE) {
                    // A dump's end. Its payload is an int: 0, or -errno if the dump failed.
                    int err = 0;
                    if (hdr.nlmsg_len >= align4(sizeof(nlmsghdr)) + sizeof err) {
                        err = read_at<int>(p + align4(sizeof(nlmsghdr)));
                    }
                    return err == 0 ? Status() : Status::error(-err, what);
                }
                if (on_message != nullptr) (*on_message)(p, hdr.nlmsg_len);
            }
            const std::size_t step = align4(hdr.nlmsg_len);
            if (step >= left) break;
            p += step;
            left -= step;
        }
    }
}

}  // namespace ranlab::netlink

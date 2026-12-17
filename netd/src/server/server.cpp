// One thread, one poll() loop.
//
// Single-threaded on purpose: open_socket_in() switches the calling thread's
// network namespace for a moment, and with one thread nothing else can run
// while it does. Requests take milliseconds, so one thread is plenty.
#include "server/server.hpp"

#include <poll.h>
#include <signal.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cstring>
#include <iostream>
#include <memory>
#include <nlohmann/json.hpp>
#include <vector>

#include "ipc/frame.hpp"
#include "netlink/socket.hpp"
#include "server/handlers.hpp"
#include "version.hpp"

namespace ranlab::netd {
namespace {

using nlohmann::json;

struct Client {
    int fd = -1;
    uid_t uid = 0;
    pid_t pid = 0;
    ipc::FrameReader reader;
};

void log_line(const std::string& s) { std::cerr << "ranlab-netd: " << s << std::endl; }

// Writes all of `data`, retrying short writes. MSG_NOSIGNAL: a client that went
// away gives EPIPE instead of killing netd with SIGPIPE.
bool send_all(int fd, const std::string& data) {
    std::size_t off = 0;
    while (off < data.size()) {
        const ssize_t n = ::send(fd, data.data() + off, data.size() - off, MSG_NOSIGNAL);
        if (n < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        off += static_cast<std::size_t>(n);
    }
    return true;
}

bool send_json(int fd, const json& j) { return send_all(fd, ipc::encode_frame(j.dump())); }

// Sends a response with file descriptors attached (SCM_RIGHTS). The kernel
// installs *copies* of the descriptors in the receiving process, so the client
// can read files it has no permission to open by name. The descriptors ride on
// the first byte of the frame; the rest is sent normally. Closes `fds`.
bool send_json_with_fds(int fd, const json& j, std::vector<int>& fds) {
    const std::string frame = ipc::encode_frame(j.dump());
    bool ok = true;
    if (fds.empty()) {
        ok = send_all(fd, frame);
    } else {
        std::vector<char> control(CMSG_SPACE(sizeof(int) * fds.size()));
        iovec iov{const_cast<char*>(frame.data()), 1};
        msghdr msg{};
        msg.msg_iov = &iov;
        msg.msg_iovlen = 1;
        msg.msg_control = control.data();
        // The field types differ between C libraries (glibc: size_t, musl:
        // socklen_t), so convert to whatever this one declares.
        msg.msg_controllen = static_cast<decltype(msg.msg_controllen)>(control.size());
        cmsghdr* cm = CMSG_FIRSTHDR(&msg);  // null only if control were too small
        if (cm == nullptr) {
            ok = false;
        } else {
            cm->cmsg_level = SOL_SOCKET;
            cm->cmsg_type = SCM_RIGHTS;
            cm->cmsg_len = static_cast<decltype(cm->cmsg_len)>(CMSG_LEN(sizeof(int) * fds.size()));
            std::memcpy(CMSG_DATA(cm), fds.data(), sizeof(int) * fds.size());
            ssize_t n;
            do {
                n = ::sendmsg(fd, &msg, MSG_NOSIGNAL);
            } while (n < 0 && errno == EINTR);
            ok = n == 1 && send_all(fd, frame.substr(1));
        }
    }
    for (const int f : fds) ::close(f);  // ours are closed; the client has its own
    fds.clear();
    return ok;
}

// Prepares `path` for bind(): removes a stale socket left by a crashed netd, but
// never a regular file, and never a socket someone is still listening on.
bool prepare_path(const std::string& path) {
    const auto slash = path.rfind('/');
    if (slash != std::string::npos && slash > 0) {
        const std::string dir = path.substr(0, slash);
        if (::mkdir(dir.c_str(), 0755) != 0 && errno != EEXIST) {
            log_line("cannot create " + dir + ": " + std::strerror(errno));
            return false;
        }
    }
    struct stat st{};
    if (::lstat(path.c_str(), &st) != 0) return errno == ENOENT;
    if (!S_ISSOCK(st.st_mode)) {
        log_line(path + " exists and is not a socket; refusing to remove it");
        return false;
    }
    const int probe = ::socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    std::strncpy(addr.sun_path, path.c_str(), sizeof addr.sun_path - 1);
    const bool live = ::connect(probe, reinterpret_cast<const sockaddr*>(&addr), sizeof addr) == 0;
    ::close(probe);
    if (live) {
        log_line("another ranlab-netd is already listening on " + path);
        return false;
    }
    return ::unlink(path.c_str()) == 0;
}

std::string summarize(const json& req) {
    std::string s = req.value("op", std::string("?"));
    if (req.contains("args") && req["args"].is_object()) {
        const auto& a = req["args"];
        for (const char* k : {"lab", "switch", "node", "iface"}) {
            if (a.contains(k) && a[k].is_string())
                s += std::string(" ") + k + "=" + a[k].get<std::string>();
        }
    }
    return s;
}

}  // namespace

int run_server(const ServerOptions& options) {
    const std::string& path = options.socket_path;
    if (path.size() >= sizeof(sockaddr_un::sun_path)) {
        log_line("socket path too long: " + path);
        return 1;
    }

    auto nl = netlink::Socket::open();
    if (!nl.ok()) {
        log_line(nl.status().message());
        return 1;
    }
    Context ctx(nl.value());

    // SIGINT/SIGTERM arrive as readable data on a signalfd, so the poll loop sees
    // them like any other event. They must be blocked for that to work.
    sigset_t sigs;
    sigemptyset(&sigs);
    sigaddset(&sigs, SIGINT);
    sigaddset(&sigs, SIGTERM);
    sigprocmask(SIG_BLOCK, &sigs, nullptr);
    const int sigfd = ::signalfd(-1, &sigs, SFD_CLOEXEC);

    if (!prepare_path(path)) return 1;
    // pcapng rings: <capture dir>/<port>/seg-*.pcapng. 0700: captured traffic is
    // private; the API gets it as file descriptors (capture_window), not by path.
    ctx.capture_dir = options.capture_dir;
    if (ctx.capture_dir.empty()) {
        const auto slash = path.rfind('/');
        ctx.capture_dir =
            (slash == std::string::npos ? std::string(".") : path.substr(0, slash)) + "/capture";
    }
    if (::mkdir(ctx.capture_dir.c_str(), 0700) != 0 && errno != EEXIST) {
        log_line("cannot create " + ctx.capture_dir + ": " + std::strerror(errno));
        return 1;
    }
    const int listener = ::socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    std::strncpy(addr.sun_path, path.c_str(), sizeof addr.sun_path - 1);
    const mode_t old_umask = ::umask(0117);  // the socket is created 0660
    const int bound = ::bind(listener, reinterpret_cast<const sockaddr*>(&addr), sizeof addr);
    ::umask(old_umask);
    if (bound != 0 || ::listen(listener, 16) != 0) {
        log_line("cannot listen on " + path + ": " + std::strerror(errno));
        return 1;
    }

    const Capabilities caps = effective_capabilities();
    log_line(std::string("version ") + kVersion + ", listening on " + path +
             " (capabilities: net_admin=" + (caps.net_admin ? "yes" : "no") + " sys_admin=" +
             (caps.sys_admin ? "yes" : "no") + " sys_ptrace=" + (caps.sys_ptrace ? "yes" : "no") +
             " net_raw=" + (caps.net_raw ? "yes" : "no") + ")");

    std::vector<std::unique_ptr<Client>> clients;
    bool running = true;
    while (running) {
        std::vector<pollfd> fds;
        fds.push_back({sigfd, POLLIN, 0});
        fds.push_back({listener, POLLIN, 0});
        for (const auto& c : clients) fds.push_back({c->fd, POLLIN, 0});
        if (::poll(fds.data(), fds.size(), -1) < 0) {
            if (errno == EINTR) continue;
            log_line(std::string("poll: ") + std::strerror(errno));
            break;
        }

        if (fds[0].revents & POLLIN) {
            signalfd_siginfo si{};
            if (::read(sigfd, &si, sizeof si) == static_cast<ssize_t>(sizeof si)) {
                log_line("got signal " + std::to_string(si.ssi_signo) + ", shutting down");
            }
            running = false;
            continue;
        }

        if (fds[1].revents & POLLIN) {
            const int fd = ::accept4(listener, nullptr, nullptr, SOCK_CLOEXEC);
            if (fd >= 0) {
                // Who is connecting? The kernel knows, and the client can't lie about it.
                ucred cred{};
                socklen_t len = sizeof cred;
                ::getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &cred, &len);
                const bool allowed = cred.uid == 0 || cred.uid == ::geteuid() ||
                                     std::find(options.allow_uids.begin(), options.allow_uids.end(),
                                               cred.uid) != options.allow_uids.end();
                if (!allowed) {
                    log_line("refused uid " + std::to_string(cred.uid) + " (pid " +
                             std::to_string(cred.pid) + ")");
                    send_json(fd, error_response(nullptr, EACCES,
                                                 "uid " + std::to_string(cred.uid) +
                                                     " may not use ranlab-netd"));
                    ::close(fd);
                } else {
                    auto c = std::make_unique<Client>();
                    c->fd = fd;
                    c->uid = cred.uid;
                    c->pid = cred.pid;
                    clients.push_back(std::move(c));
                }
            }
        }

        for (std::size_t i = 2; i < fds.size(); ++i) {
            if (fds[i].revents == 0) continue;
            Client& c = *clients[i - 2];
            char buf[65536];
            const ssize_t n = ::recv(c.fd, buf, sizeof buf, 0);
            bool keep = n > 0;
            if (keep) c.reader.feed(buf, static_cast<std::size_t>(n));
            std::string payload;
            for (;;) {
                if (!keep) break;
                const auto next = c.reader.next(payload);
                if (next == ipc::FrameReader::Next::kNeedMore) break;
                if (next == ipc::FrameReader::Next::kTooLarge) {
                    send_json(c.fd, error_response(nullptr, EINVAL, "frame larger than 1 MiB"));
                    keep = false;
                    break;
                }
                json resp;
                json req;
                try {
                    req = json::parse(payload);
                    resp = handle_request(req, ctx);
                } catch (const json::parse_error& e) {
                    resp =
                        error_response(nullptr, EINVAL, std::string("invalid JSON: ") + e.what());
                }
                log_line("uid " + std::to_string(c.uid) + " " + summarize(req) + " -> " +
                         (resp.value("ok", false)
                              ? std::string(resp["result"].value("changed", false) ? "ok (changed)"
                                                                                   : "ok")
                              : resp["error"].value("message", std::string("error"))));
                keep = send_json_with_fds(c.fd, resp, ctx.outgoing_fds);
            }
            if (!keep) {
                ::close(c.fd);
                c.fd = -1;
            }
        }
        clients.erase(std::remove_if(clients.begin(), clients.end(),
                                     [](const std::unique_ptr<Client>& c) { return c->fd < 0; }),
                      clients.end());
    }

    for (const auto& c : clients) ::close(c->fd);
    ::close(listener);
    ::unlink(path.c_str());
    ::close(sigfd);
    return 0;
}

}  // namespace ranlab::netd

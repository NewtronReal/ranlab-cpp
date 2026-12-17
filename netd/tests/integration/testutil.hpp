// Helpers shared by the integration tests.
#pragma once

#include <sched.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <array>
#include <cstdio>
#include <memory>
#include <string>

namespace ranlab::testutil {

// Runs a shell command and returns its combined stdout and stderr.
inline std::string sh(const std::string& cmd) {
    std::array<char, 4096> buf{};
    std::string out;
    const std::unique_ptr<FILE, int (*)(FILE*)> p(::popen((cmd + " 2>&1").c_str(), "r"), ::pclose);
    if (!p) return out;
    while (std::fgets(buf.data(), static_cast<int>(buf.size()), p.get()) != nullptr) {
        out += buf.data();
    }
    return out;
}

// A child process in a new network namespace: our stand-in for a container.
class FakeNode {
  public:
    FakeNode() {
        int ready[2];
        if (::pipe(ready) != 0) return;
        pid_ = ::fork();
        if (pid_ == 0) {  // child: new netns, tell the parent, then wait to be killed
            ::close(ready[0]);
            const char ok = ::unshare(CLONE_NEWNET) == 0 ? '1' : '0';
            (void)!::write(ready[1], &ok, 1);
            for (;;) ::pause();
        }
        ::close(ready[1]);
        char ok = '0';
        if (::read(ready[0], &ok, 1) != 1 || ok != '1') {
            stop();
        }
        ::close(ready[0]);
    }
    ~FakeNode() { stop(); }
    FakeNode(const FakeNode&) = delete;
    FakeNode& operator=(const FakeNode&) = delete;

    pid_t pid() const { return pid_; }
    // Run a command inside the node's namespace.
    std::string exec(const std::string& cmd) const {
        return sh("nsenter --net=/proc/" + std::to_string(pid_) + "/ns/net " + cmd);
    }

  private:
    void stop() {
        if (pid_ > 0) {
            ::kill(pid_, SIGKILL);
            ::waitpid(pid_, nullptr, 0);
            pid_ = -1;
        }
    }
    pid_t pid_ = -1;
};

}  // namespace ranlab::testutil

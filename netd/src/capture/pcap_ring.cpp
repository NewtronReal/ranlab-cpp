#include "capture/pcap_ring.hpp"

#include <dirent.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cerrno>
#include <cstdio>
#include <cstring>
#include <memory>

namespace ranlab::capture {
namespace {

// Writes everything, or returns false with errno set.
bool write_all(int fd, const char* p, std::size_t n) {
    while (n > 0) {
        const ssize_t w = ::write(fd, p, n);
        if (w < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        p += w;
        n -= static_cast<std::size_t>(w);
    }
    return true;
}

void close_segment(int& wfd, int& rfd) {
    if (wfd >= 0) ::close(wfd);
    if (rfd >= 0) ::close(rfd);
    wfd = rfd = -1;
}

}  // namespace

Result<std::unique_ptr<PcapRing>> PcapRing::open(std::string dir, std::string header,
                                                 const RingLimits& limits) {
    if (::mkdir(dir.c_str(), 0700) != 0 && errno != EEXIST) {
        return Status::error(errno, "create capture directory " + dir);
    }
    // Segments left by a netd that crashed: remove them (only our own names), or
    // O_EXCL would refuse seg-000001 forever.
    if (DIR* d = ::opendir(dir.c_str()); d != nullptr) {
        while (const dirent* e = ::readdir(d)) {
            unsigned seq = 0;
            char tail[16] = {};
            if (std::sscanf(e->d_name, "seg-%6u.pcapn%1s", &seq, tail) == 2 &&
                std::strcmp(tail, "g") == 0 && std::strlen(e->d_name) == 17) {
                ::unlinkat(::dirfd(d), e->d_name, 0);
            }
        }
        ::closedir(d);
    }
    std::unique_ptr<PcapRing> r(new PcapRing());
    r->dir_ = std::move(dir);
    r->header_ = std::move(header);
    r->limits_ = limits;
    if (r->limits_.segments == 0) r->limits_.segments = 1;
    return r;
}

PcapRing::~PcapRing() {
    std::lock_guard<std::mutex> lock(mu_);
    for (auto& s : segs_) {
        close_segment(s.wfd, s.rfd);
        ::unlink(s.path.c_str());
    }
    ::rmdir(dir_.c_str());  // only succeeds when empty: never removes anything else
}

Status PcapRing::rotate() {  // mu_ held
    char name[32];
    std::snprintf(name, sizeof name, "/seg-%06u.pcapng", next_seq_++);
    Segment s;
    s.path = dir_ + name;
    // O_EXCL: never write into a file that is already there (a stale or planted one).
    s.wfd = ::open(s.path.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (s.wfd < 0) return Status::error(errno, "create " + s.path);
    s.rfd = ::open(s.path.c_str(), O_RDONLY | O_CLOEXEC);
    if (s.rfd < 0 || !write_all(s.wfd, header_.data(), header_.size())) {
        const int err = errno;
        close_segment(s.wfd, s.rfd);
        ::unlink(s.path.c_str());
        return Status::error(err, "start " + s.path);
    }
    s.bytes = header_.size();
    if (!segs_.empty()) {  // the old newest is finished: no more writes
        ::close(segs_.back().wfd);
        segs_.back().wfd = -1;
    }
    segs_.push_back(std::move(s));
    while (segs_.size() > limits_.segments) {
        Segment& old = segs_.front();
        close_segment(old.wfd, old.rfd);  // a reader's dup keeps the data alive
        ::unlink(old.path.c_str());
        segs_.pop_front();
    }
    return {};
}

void PcapRing::write(const std::string& records) {
    if (records.empty()) return;
    std::lock_guard<std::mutex> lock(mu_);
    if (!error_.empty()) return;
    if (segs_.empty() || segs_.back().bytes + records.size() > limits_.segment_bytes) {
        const Status s = rotate();
        if (!s.ok()) {
            error_ = s.message();
            return;
        }
    }
    Segment& cur = segs_.back();
    if (!write_all(cur.wfd, records.data(), records.size())) {
        error_ = "write " + cur.path + ": " + std::strerror(errno);
        return;
    }
    cur.bytes += records.size();  // only now are these bytes "complete"
}

std::vector<PcapRing::Piece> PcapRing::snapshot() const {
    std::lock_guard<std::mutex> lock(mu_);
    std::vector<Piece> out;
    for (const auto& s : segs_) {
        const int fd = ::fcntl(s.rfd, F_DUPFD_CLOEXEC, 0);
        if (fd >= 0) out.push_back({fd, s.bytes});
    }
    return out;
}

std::string PcapRing::error() const {
    std::lock_guard<std::mutex> lock(mu_);
    return error_;
}

std::uint64_t PcapRing::bytes() const {
    std::lock_guard<std::mutex> lock(mu_);
    std::uint64_t n = 0;
    for (const auto& s : segs_) n += s.bytes;
    return n;
}

std::size_t PcapRing::segments() const {
    std::lock_guard<std::mutex> lock(mu_);
    return segs_.size();
}

}  // namespace ranlab::capture

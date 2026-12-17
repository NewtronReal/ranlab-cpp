#include "capture/worker.hpp"

#include <arpa/inet.h>
#include <linux/if_ether.h>
#include <linux/if_packet.h>
#include <net/if.h>
#include <poll.h>
#include <sys/eventfd.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cerrno>
#include <cstdint>
#include <cstring>

#include "capture/pcapng.hpp"

namespace ranlab::capture {
namespace {

// The block header's status word is shared with the kernel: read it with acquire
// (see the packets the kernel wrote before it said "yours"), write it with release
// (we are done with them before we say "yours" back).
std::uint32_t load_status(const tpacket_block_desc* b) {
    return __atomic_load_n(&b->hdr.bh1.block_status, __ATOMIC_ACQUIRE);
}
void give_back(tpacket_block_desc* b) {
    __atomic_store_n(&b->hdr.bh1.block_status, TP_STATUS_KERNEL, __ATOMIC_RELEASE);
}

// TPACKET_ALIGN() from the kernel header, without its signed ~ (-Wsign-conversion).
constexpr std::size_t kLlOffset =
    (sizeof(tpacket3_hdr) + TPACKET_ALIGNMENT - 1) / TPACKET_ALIGNMENT * TPACKET_ALIGNMENT;

Status sys_error(const std::string& what, const std::string& ifname) {
    return Status::error(errno, what + " on " + ifname);
}

}  // namespace

Result<std::unique_ptr<Worker>> Worker::start(const std::string& ifname, const RingOptions& options,
                                              std::unique_ptr<PcapRing> pcap) {
    std::unique_ptr<Worker> w(new Worker());
    w->ifname_ = ifname;
    w->opt_ = options;
    w->pcap_ = std::move(pcap);
    w->ifindex_ = static_cast<int>(::if_nametoindex(ifname.c_str()));
    if (w->ifindex_ == 0) return sys_error("find interface", ifname);

    // Protocol 0: the socket receives nothing yet. With ETH_P_ALL here it would
    // start receiving from *every* interface before bind() narrows it down.
    w->fd_ = ::socket(AF_PACKET, SOCK_RAW | SOCK_CLOEXEC, 0);
    if (w->fd_ < 0) return sys_error("open packet socket (needs CAP_NET_RAW)", ifname);

    int version = TPACKET_V3;
    if (::setsockopt(w->fd_, SOL_PACKET, PACKET_VERSION, &version, sizeof version) != 0) {
        return sys_error("set TPACKET_V3", ifname);
    }
    tpacket_req3 req{};
    req.tp_block_size = static_cast<unsigned>(options.block_size);
    req.tp_block_nr = options.block_count;
    req.tp_frame_size = TPACKET_ALIGNMENT << 7;  // 2048: V3 packets are variable-size anyway
    req.tp_frame_nr = req.tp_block_size / req.tp_frame_size * req.tp_block_nr;
    req.tp_retire_blk_tov = options.block_timeout_ms;
    if (::setsockopt(w->fd_, SOL_PACKET, PACKET_RX_RING, &req, sizeof req) != 0) {
        return sys_error("set up the receive ring", ifname);
    }
    w->ring_bytes_ = options.block_size * options.block_count;
    void* ring = ::mmap(nullptr, w->ring_bytes_, PROT_READ | PROT_WRITE, MAP_SHARED, w->fd_, 0);
    if (ring == MAP_FAILED) return sys_error("map the receive ring", ifname);
    w->ring_ = static_cast<unsigned char*>(ring);

    sockaddr_ll ll{};
    ll.sll_family = AF_PACKET;
    ll.sll_protocol = htons(ETH_P_ALL);  // now: every protocol, this interface only
    ll.sll_ifindex = w->ifindex_;
    if (::bind(w->fd_, reinterpret_cast<const sockaddr*>(&ll), sizeof ll) != 0) {
        return sys_error("bind the packet socket", ifname);
    }

    w->stop_fd_ = ::eventfd(0, EFD_CLOEXEC);
    if (w->stop_fd_ < 0) return sys_error("create eventfd", ifname);
    w->running_.store(true);
    Worker* raw = w.get();
    w->thread_ = std::thread([raw] { raw->loop(); });
    return w;
}

Worker::~Worker() {
    if (thread_.joinable()) {
        const std::uint64_t one = 1;
        (void)!::write(stop_fd_, &one, sizeof one);
        thread_.join();
    }
    if (ring_ != nullptr) ::munmap(ring_, ring_bytes_);
    if (fd_ >= 0) ::close(fd_);
    if (stop_fd_ >= 0) ::close(stop_fd_);
}

std::string Worker::error() const {
    std::lock_guard<std::mutex> lock(mu_);
    return error_;
}

Counters Worker::snapshot() const {
    std::lock_guard<std::mutex> lock(mu_);
    return counters_;
}

void Worker::stop_with(const std::string& why) {
    std::lock_guard<std::mutex> lock(mu_);
    error_ = why;
    running_.store(false);
}

void Worker::read_drops() {
    // Reading the statistics also resets them, so add, don't assign.
    tpacket_stats_v3 st{};
    socklen_t len = sizeof st;
    if (::getsockopt(fd_, SOL_PACKET, PACKET_STATISTICS, &st, &len) == 0 && st.tp_drops > 0) {
        std::lock_guard<std::mutex> lock(mu_);
        counters_.drops += st.tp_drops;
    }
}

void Worker::walk_block(unsigned char* block) {
    auto* desc = reinterpret_cast<tpacket_block_desc*>(block);
    auto* hdr = reinterpret_cast<tpacket3_hdr*>(block + desc->hdr.bh1.offset_to_first_pkt);
    std::string records;                     // this block's pcapng records, written in one go below
    std::unique_lock<std::mutex> lock(mu_);  // once per block, not per packet
    for (std::uint32_t i = 0; i < desc->hdr.bh1.num_pkts; ++i) {
        const auto* base = reinterpret_cast<const unsigned char*>(hdr);
        // After the header: a sockaddr_ll that says which way the packet went.
        const auto* ll = reinterpret_cast<const sockaddr_ll*>(base + kLlOffset);
        const bool vlan_valid = (hdr->tp_status & TP_STATUS_VLAN_VALID) != 0;
        const FrameInfo f = classify(base + hdr->tp_mac, hdr->tp_snaplen, vlan_valid,
                                     static_cast<std::uint16_t>(hdr->hv1.tp_vlan_tci));
        // tp_len is the length on the wire; tp_snaplen what fitted in the ring.
        const bool outgoing = ll->sll_pkttype == PACKET_OUTGOING;
        counters_.add(f, hdr->tp_len, outgoing);
        if (pcap_ != nullptr) {
            pcapng::Tag tag;
            tag.present = vlan_valid;
            tag.tci = static_cast<std::uint16_t>(hdr->hv1.tp_vlan_tci);  // priority kept
            if ((hdr->tp_status & TP_STATUS_VLAN_TPID_VALID) != 0) {
                tag.tpid = static_cast<std::uint16_t>(hdr->hv1.tp_vlan_tpid);
            }
            // Inbound/outbound as the host end saw it: inbound came from the node.
            pcapng::append_packet(
                records, std::uint64_t{hdr->tp_sec} * 1000000000ULL + hdr->tp_nsec,
                base + hdr->tp_mac, hdr->tp_snaplen, hdr->tp_len,
                outgoing ? pcapng::Direction::kOutbound : pcapng::Direction::kInbound, tag);
        }
        hdr = reinterpret_cast<tpacket3_hdr*>(reinterpret_cast<unsigned char*>(hdr) +
                                              hdr->tp_next_offset);
    }
    lock.unlock();  // file I/O without holding up snapshot()
    if (pcap_ != nullptr) pcap_->write(records);
}

void Worker::loop() {
    unsigned current = 0;
    while (true) {
        auto* block = ring_ + static_cast<std::size_t>(current) * opt_.block_size;
        auto* desc = reinterpret_cast<tpacket_block_desc*>(block);
        if ((load_status(desc) & TP_STATUS_USER) != 0) {
            walk_block(block);
            give_back(desc);
            current = (current + 1) % opt_.block_count;
            continue;  // the next block may be ready too
        }
        read_drops();
        pollfd fds[2] = {{fd_, POLLIN, 0}, {stop_fd_, POLLIN, 0}};
        if (::poll(fds, 2, 1000) < 0) {
            if (errno == EINTR) continue;
            stop_with(std::string("poll: ") + std::strerror(errno));
            return;
        }
        if ((fds[1].revents & POLLIN) != 0) {
            running_.store(false);  // asked to stop: not an error
            return;
        }
        if ((fds[0].revents & POLLERR) != 0) {
            // The kernel sets ENETDOWN on the socket when the interface goes down.
            // Down is fine: capture resumes on up. Clear the error, or poll() would
            // report it forever.
            int err = 0;
            socklen_t len = sizeof err;
            ::getsockopt(fd_, SOL_SOCKET, SO_ERROR, &err, &len);
        }
        if ((fds[0].revents & POLLIN) == 0) {
            // Nothing to read (a timeout, or an error): is the interface still there?
            // A deleted interface doesn't always wake us, so look at least once a second.
            char name[IF_NAMESIZE] = {};
            if (::if_indextoname(static_cast<unsigned>(ifindex_), name) == nullptr) {
                stop_with("interface " + ifname_ + " is gone");
                return;
            }
        }
    }
}

}  // namespace ranlab::capture

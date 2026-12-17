// One capture worker per port: an AF_PACKET socket with a TPACKET_V3 ring, read
// by its own thread.
//
// TPACKET_V3 in one paragraph: the kernel and netd share a memory area (mmap) cut
// into blocks. The kernel fills a block with packets, then flips the block's
// status to TP_STATUS_USER ("yours"). netd walks the packets in it and flips it
// back to TP_STATUS_KERNEL. No system call per packet and no copy: that is the
// point. If netd is too slow and every block is still "yours", the kernel drops
// the packet and counts it (PACKET_STATISTICS).
#pragma once

#include <atomic>
#include <cstddef>
#include <memory>
#include <mutex>
#include <string>
#include <thread>

#include "capture/counters.hpp"
#include "capture/pcap_ring.hpp"
#include "common/status.hpp"

namespace ranlab::capture {

struct RingOptions {
    std::size_t block_size = 1u << 20;  // a multiple of the page size (16 KiB on this Mac)
    unsigned block_count = 8;           // 8 MiB of ring per port
    unsigned block_timeout_ms = 100;    // hand over a part-filled block after this long
};

class Worker {
  public:
    // Opens the ring on `ifname` and starts the thread. With `pcap`, every frame
    // is also written to that pcapng ring (with stripped VLAN tags put back).
    static Result<std::unique_ptr<Worker>> start(const std::string& ifname,
                                                 const RingOptions& options = {},
                                                 std::unique_ptr<PcapRing> pcap = nullptr);
    ~Worker();  // stops the thread and unmaps the ring
    Worker(const Worker&) = delete;
    Worker& operator=(const Worker&) = delete;

    const std::string& ifname() const { return ifname_; }
    bool running() const { return running_.load(); }
    std::string error() const;  // why it stopped, when !running()
    Counters snapshot() const;
    const PcapRing* pcap() const { return pcap_.get(); }  // null without one

  private:
    Worker() = default;
    void loop();
    void walk_block(unsigned char* block);
    void read_drops();
    void stop_with(const std::string& why);

    std::string ifname_;
    int ifindex_ = 0;
    int fd_ = -1;
    int stop_fd_ = -1;  // an eventfd: the destructor writes to it to wake the thread
    unsigned char* ring_ = nullptr;
    std::size_t ring_bytes_ = 0;
    RingOptions opt_;

    mutable std::mutex mu_;  // guards counters_ and error_
    Counters counters_;
    std::string error_;
    std::unique_ptr<PcapRing> pcap_;  // written by the worker thread only
    std::atomic<bool> running_{false};
    std::thread thread_;
};

}  // namespace ranlab::capture

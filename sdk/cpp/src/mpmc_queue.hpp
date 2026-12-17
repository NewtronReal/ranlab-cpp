// A bounded, lock-free, multi-producer multi-consumer queue (Dmitry Vyukov's
// design), with "drop the oldest when full" built on top.
//
// Why lock-free: node code calls stage()/metric()/log() from any thread, including
// real-time ones. A mutex there could make a real-time thread wait for a
// low-priority thread that holds it (priority inversion). Here producers and the
// consumer coordinate only through atomic counters, so nobody ever sleeps on a lock.
//
// How it works. The buffer is a ring of N cells (N a power of two). Each cell has
// a sequence number that says whose turn it is:
//   seq == pos       the cell is free for the producer that claims position `pos`
//   seq == pos + 1   the cell holds data for the consumer at position `pos`
// A producer reads enqueue_pos, checks the cell's seq, and claims the position with
// a compare-and-swap; only the winner writes the cell, then publishes it by setting
// seq = pos + 1 (release). A consumer does the mirror image with dequeue_pos and,
// after taking the data, sets seq = pos + N: free for the producer one lap later.
// The release/acquire pairs on `seq` make the data written before the store visible
// to whoever loads seq after it.
#pragma once

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <utility>

namespace ranlab::detail {

template <class T>
class MpmcQueue {
  public:
    explicit MpmcQueue(std::size_t capacity) : mask_(round_up(capacity) - 1) {
        cells_ = std::make_unique<Cell[]>(mask_ + 1);
        for (std::size_t i = 0; i <= mask_; ++i) cells_[i].seq.store(i, std::memory_order_relaxed);
    }
    MpmcQueue(const MpmcQueue&) = delete;
    MpmcQueue& operator=(const MpmcQueue&) = delete;

    std::size_t capacity() const { return mask_ + 1; }

    bool try_push(T&& value) {
        std::size_t pos = enqueue_.load(std::memory_order_relaxed);
        for (;;) {
            Cell& cell = cells_[pos & mask_];
            const std::size_t seq = cell.seq.load(std::memory_order_acquire);
            const auto diff = static_cast<std::intptr_t>(seq) - static_cast<std::intptr_t>(pos);
            if (diff == 0) {  // free: try to claim this position
                if (enqueue_.compare_exchange_weak(pos, pos + 1, std::memory_order_relaxed)) {
                    cell.data = std::move(value);
                    cell.seq.store(pos + 1, std::memory_order_release);
                    return true;
                }  // lost the race: pos now holds the current value, try again
            } else if (diff < 0) {
                return false;  // the cell still holds data from one lap ago: full
            } else {
                pos = enqueue_.load(std::memory_order_relaxed);  // another producer moved on
            }
        }
    }

    bool try_pop(T& out) {
        std::size_t pos = dequeue_.load(std::memory_order_relaxed);
        for (;;) {
            Cell& cell = cells_[pos & mask_];
            const std::size_t seq = cell.seq.load(std::memory_order_acquire);
            const auto diff = static_cast<std::intptr_t>(seq) - static_cast<std::intptr_t>(pos + 1);
            if (diff == 0) {
                if (dequeue_.compare_exchange_weak(pos, pos + 1, std::memory_order_relaxed)) {
                    out = std::move(cell.data);
                    cell.seq.store(pos + mask_ + 1, std::memory_order_release);
                    return true;
                }
            } else if (diff < 0) {
                return false;  // empty
            } else {
                pos = dequeue_.load(std::memory_order_relaxed);
            }
        }
    }

    // Pushes; when full, pops (and discards) the oldest first. Returns how many
    // items were dropped to make room. Producers may pop because the queue allows
    // several consumers.
    std::size_t push_drop_oldest(T&& value) {
        std::size_t dropped = 0;
        while (!try_push(std::move(value))) {
            T old;
            if (try_pop(old)) ++dropped;
        }
        return dropped;
    }

    // Approximate (other threads move the counters), good enough for "is it empty?".
    std::size_t size_approx() const {
        const std::size_t e = enqueue_.load(std::memory_order_acquire);
        const std::size_t d = dequeue_.load(std::memory_order_acquire);
        return e >= d ? e - d : 0;
    }

  private:
    struct Cell {
        std::atomic<std::size_t> seq{0};
        T data{};
    };

    static std::size_t round_up(std::size_t n) {
        std::size_t p = 2;
        while (p < n) p <<= 1;
        return p;
    }

    const std::size_t mask_;
    std::unique_ptr<Cell[]> cells_;
    // On separate cache lines: producers hammer one, the consumer the other. Sharing
    // a line would make every CAS on one invalidate the other ("false sharing").
    alignas(64) std::atomic<std::size_t> enqueue_{0};
    alignas(64) std::atomic<std::size_t> dequeue_{0};
};

}  // namespace ranlab::detail

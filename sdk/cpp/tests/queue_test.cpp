#include <gtest/gtest.h>

#include <atomic>
#include <cstddef>
#include <string>
#include <thread>
#include <vector>

#include "mpmc_queue.hpp"

using ranlab::detail::MpmcQueue;

TEST(MpmcQueue, CapacityRoundsUpToAPowerOfTwo) {
    EXPECT_EQ(MpmcQueue<int>(1000).capacity(), 1024u);
    EXPECT_EQ(MpmcQueue<int>(8).capacity(), 8u);
    EXPECT_EQ(MpmcQueue<int>(1).capacity(), 2u);
}

TEST(MpmcQueue, FifoAndFull) {
    MpmcQueue<int> q(4);
    for (int i = 0; i < 4; ++i) EXPECT_TRUE(q.try_push(int{i}));
    EXPECT_FALSE(q.try_push(99));  // full
    int v = -1;
    for (int i = 0; i < 4; ++i) {
        ASSERT_TRUE(q.try_pop(v));
        EXPECT_EQ(v, i);
    }
    EXPECT_FALSE(q.try_pop(v));  // empty
}

TEST(MpmcQueue, DropOldestKeepsTheNewest) {
    MpmcQueue<int> q(4);
    std::size_t dropped = 0;
    for (int i = 0; i < 10; ++i) dropped += q.push_drop_oldest(int{i});
    EXPECT_EQ(dropped, 6u);
    int v = -1;
    for (int want = 6; want < 10; ++want) {
        ASSERT_TRUE(q.try_pop(v));
        EXPECT_EQ(v, want);
    }
}

TEST(MpmcQueue, WrapsAroundManyTimes) {
    MpmcQueue<std::string> q(2);
    std::string out;
    for (int i = 0; i < 10000; ++i) {
        ASSERT_TRUE(q.try_push(std::to_string(i)));
        ASSERT_TRUE(q.try_pop(out));
        ASSERT_EQ(out, std::to_string(i));
    }
}

// Several producers, one consumer, a queue big enough to never drop: every item
// arrives exactly once, and each producer's items arrive in its own order.
TEST(MpmcQueue, ConcurrentProducersLoseNothingAndKeepPerProducerOrder) {
    constexpr int kProducers = 4;
    constexpr int kEach = 50000;
    MpmcQueue<long> q(1024);
    std::atomic<int> done{0};
    std::vector<std::thread> producers;
    for (int p = 0; p < kProducers; ++p) {
        producers.emplace_back([&, p] {
            for (int i = 0; i < kEach; ++i) {
                long item = static_cast<long>(p) * kEach + i;
                while (!q.try_push(std::move(item))) std::this_thread::yield();  // full: wait
            }
            done.fetch_add(1);
        });
    }
    std::vector<int> next(kProducers, 0);
    long received = 0;
    long item = 0;
    while (received < static_cast<long>(kProducers) * kEach) {
        if (!q.try_pop(item)) {
            std::this_thread::yield();
            continue;
        }
        const auto p = static_cast<std::size_t>(item / kEach);
        ASSERT_EQ(item % kEach, next[p]) << "producer " << p << " out of order";
        ++next[p];
        ++received;
    }
    for (auto& t : producers) t.join();
    EXPECT_EQ(done.load(), kProducers);
    EXPECT_FALSE(q.try_pop(item));
}

// Producers that drop the oldest when full, racing a consumer: nothing is
// duplicated, and received + dropped == produced.
TEST(MpmcQueue, DropOldestUnderContentionAccountsForEveryItem) {
    constexpr int kProducers = 4;
    constexpr int kEach = 20000;
    MpmcQueue<long> q(64);
    std::atomic<std::size_t> dropped{0};
    std::atomic<bool> producing{true};
    std::vector<char> seen(static_cast<std::size_t>(kProducers) * kEach, 0);
    long received = 0;
    std::thread consumer([&] {
        long item = 0;
        while (producing.load() || q.size_approx() > 0) {
            if (q.try_pop(item)) {
                ASSERT_EQ(seen[static_cast<std::size_t>(item)], 0) << "duplicate " << item;
                seen[static_cast<std::size_t>(item)] = 1;
                ++received;
            }
        }
        while (q.try_pop(item)) {
            seen[static_cast<std::size_t>(item)] = 1;
            ++received;
        }
    });
    std::vector<std::thread> producers;
    for (int p = 0; p < kProducers; ++p) {
        producers.emplace_back([&, p] {
            for (int i = 0; i < kEach; ++i) {
                dropped.fetch_add(q.push_drop_oldest(static_cast<long>(p) * kEach + i));
            }
        });
    }
    for (auto& t : producers) t.join();
    producing.store(false);
    consumer.join();
    EXPECT_EQ(static_cast<std::size_t>(received) + dropped.load(),
              static_cast<std::size_t>(kProducers) * kEach);
}

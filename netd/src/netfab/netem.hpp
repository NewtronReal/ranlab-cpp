#pragma once
// tc netem on a link's egress: the root qdisc that delays, jitters, drops and
// rate-limits what the link sends. Same as
//   tc qdisc replace dev PORT root netem delay D jitter J loss L% rate R
//   tc qdisc del dev PORT root
// but over rtnetlink (RTM_NEWQDISC / RTM_DELQDISC / RTM_GETQDISC).

#include <cstdint>
#include <optional>

#include "common/status.hpp"
#include "netlink/socket.hpp"

namespace ranlab::netfab {

struct Netem {
    std::uint64_t delay_ns = 0;
    std::uint64_t jitter_ns = 0;
    std::uint32_t loss = 0;        // probability scaled to 0..UINT32_MAX, as the kernel keeps it
    std::uint64_t rate_bytes = 0;  // bytes per second; 0 = no rate limit

    bool empty() const { return delay_ns == 0 && jitter_ns == 0 && loss == 0 && rate_bytes == 0; }
    bool operator==(const Netem& o) const {
        return delay_ns == o.delay_ns && jitter_ns == o.jitter_ns && loss == o.loss &&
               rate_bytes == o.rate_bytes;
    }
    bool operator!=(const Netem& o) const { return !(*this == o); }
};

// The lab file's units (µs, percent, Mbit/s) to the kernel's.
Netem netem_from(std::uint64_t delay_us, std::uint64_t jitter_us, double loss_pct,
                 double rate_mbit);

// The netem root qdisc on `ifindex`, or nullopt when its root qdisc is anything else.
Result<std::optional<Netem>> read_netem(netlink::Socket& nl, int ifindex);

// Makes the link's root qdisc this netem (create or replace). `n` must not be empty.
Status set_netem(netlink::Socket& nl, int ifindex, const Netem& n);

// Removes the root qdisc, restoring the kernel's default. Fine when there is none.
Status clear_root_qdisc(netlink::Socket& nl, int ifindex);

}  // namespace ranlab::netfab

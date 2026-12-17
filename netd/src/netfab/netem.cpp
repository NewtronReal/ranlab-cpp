#include "netfab/netem.hpp"

#include <linux/pkt_sched.h>
#include <linux/rtnetlink.h>
#include <sys/socket.h>

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstring>
#include <limits>
#include <string>
#include <vector>

#include "netlink/attr.hpp"

namespace ranlab::netfab {
namespace {

constexpr std::uint32_t kLimit = 1000;  // packets queued in netem, tc's default

// Appends one netlink attribute (header, payload, padding) to `out`.
void append_attr(std::vector<std::uint8_t>& out, std::uint16_t type, const void* data,
                 std::size_t len) {
    nlattr h{};  // sizeof(nlattr) is 4, already aligned (NLA_HDRLEN is an int macro)
    h.nla_len = static_cast<std::uint16_t>(sizeof h + len);
    h.nla_type = type;
    const auto* hb = reinterpret_cast<const std::uint8_t*>(&h);
    out.insert(out.end(), hb, hb + sizeof h);
    const auto* p = static_cast<const std::uint8_t*>(data);
    out.insert(out.end(), p, p + len);
    out.resize(netlink::align4(out.size()), 0);
}

}  // namespace

Netem netem_from(std::uint64_t delay_us, std::uint64_t jitter_us, double loss_pct,
                 double rate_mbit) {
    Netem n;
    n.delay_ns = delay_us * 1000U;
    n.jitter_ns = jitter_us * 1000U;
    // tc: loss = percent / 100 * UINT32_MAX, rounded.
    const double p = std::fmin(std::fmax(loss_pct, 0.0), 100.0) / 100.0;
    n.loss = static_cast<std::uint32_t>(
        std::llround(p * static_cast<double>(std::numeric_limits<std::uint32_t>::max())));
    n.rate_bytes = static_cast<std::uint64_t>(std::llround(std::fmax(rate_mbit, 0.0) * 125000.0));
    return n;
}

Status set_netem(netlink::Socket& nl, int ifindex, const Netem& n) {
    const std::string what = "set netem on ifindex " + std::to_string(ifindex);
    if (n.empty()) return Status::error(EINVAL, what, "no impairment given; clear it instead");

    netlink::Message m(RTM_NEWQDISC, NLM_F_REQUEST | NLM_F_ACK | NLM_F_CREATE | NLM_F_REPLACE);
    tcmsg t{};
    t.tcm_family = AF_UNSPEC;
    t.tcm_ifindex = ifindex;
    t.tcm_parent = TC_H_ROOT;
    m.put_header(t);
    m.put_string(TCA_KIND, "netem");

    // netem's options are the old fixed struct, *followed by* attributes, all in
    // one TCA_OPTIONS (the kernel parses it with nla_parse_nested_compat). Delay
    // and jitter go in the 64-bit nanosecond attributes; the struct's own fields
    // are in scheduler ticks and stay 0.
    tc_netem_qopt q{};
    q.limit = kLimit;
    q.loss = n.loss;
    std::vector<std::uint8_t> opts(sizeof q);
    std::memcpy(opts.data(), &q, sizeof q);
    const auto delay = static_cast<std::int64_t>(n.delay_ns);
    const auto jitter = static_cast<std::int64_t>(n.jitter_ns);
    append_attr(opts, TCA_NETEM_LATENCY64, &delay, sizeof delay);
    append_attr(opts, TCA_NETEM_JITTER64, &jitter, sizeof jitter);
    // Always sent, 0 meaning "no limit": replacing a netem with a netem is a
    // *change*, and the kernel keeps any setting whose attribute is missing. Left
    // out, an old rate would survive a new "delay only".
    tc_netem_rate r{};
    r.rate = static_cast<std::uint32_t>(
        std::min<std::uint64_t>(n.rate_bytes, std::numeric_limits<std::uint32_t>::max()));
    append_attr(opts, TCA_NETEM_RATE, &r, sizeof r);
    if (n.rate_bytes > std::numeric_limits<std::uint32_t>::max()) {
        append_attr(opts, TCA_NETEM_RATE64, &n.rate_bytes, sizeof n.rate_bytes);
    }
    m.put_attr(TCA_OPTIONS, opts.data(), opts.size());
    return nl.request(m, what);
}

Status clear_root_qdisc(netlink::Socket& nl, int ifindex) {
    netlink::Message m(RTM_DELQDISC, NLM_F_REQUEST | NLM_F_ACK);
    tcmsg t{};
    t.tcm_family = AF_UNSPEC;
    t.tcm_ifindex = ifindex;
    t.tcm_parent = TC_H_ROOT;
    m.put_header(t);
    Status s = nl.request(m, "clear root qdisc on ifindex " + std::to_string(ifindex));
    // Nothing to remove: the default root qdisc can't be deleted (ENOENT, or
    // EINVAL for "noqueue" on older kernels). That is the state we want.
    if (s.code() == ENOENT || s.code() == EINVAL) return Status();
    return s;
}

Result<std::optional<Netem>> read_netem(netlink::Socket& nl, int ifindex) {
    netlink::Message m(RTM_GETQDISC, NLM_F_REQUEST | NLM_F_DUMP);
    tcmsg t{};
    t.tcm_family = AF_UNSPEC;
    t.tcm_ifindex = ifindex;  // the kernel may ignore it in a dump: filter below too
    m.put_header(t);

    std::optional<Netem> found;
    bool malformed = false;
    Status s = nl.dump(m, "read qdiscs", [&](const std::uint8_t* msg, std::size_t len) {
        // Header, tcmsg, attributes; copied out (the buffer has no alignment promise).
        const std::size_t head = netlink::align4(sizeof(nlmsghdr));
        const std::size_t body = head + netlink::align4(sizeof(tcmsg));
        if (len < body) return;
        nlmsghdr h{};
        std::memcpy(&h, msg, sizeof h);
        tcmsg tm{};
        std::memcpy(&tm, msg + head, sizeof tm);
        if (h.nlmsg_type != RTM_NEWQDISC) return;
        if (tm.tcm_ifindex != ifindex || tm.tcm_parent != TC_H_ROOT) return;
        const auto attrs = netlink::parse_attrs(msg + body, len - body);
        const auto* kind = netlink::find_attr(attrs, TCA_KIND);
        if (kind == nullptr || kind->str() != "netem") return;
        const auto* opts = netlink::find_attr(attrs, TCA_OPTIONS);
        if (opts == nullptr || opts->len < sizeof(tc_netem_qopt)) {
            malformed = true;
            return;
        }
        tc_netem_qopt q{};
        std::memcpy(&q, opts->data, sizeof q);
        Netem n;
        n.loss = q.loss;
        const auto inner = netlink::parse_attrs(opts->data + sizeof q, opts->len - sizeof q);
        auto get64 = [&](std::uint16_t type) -> std::uint64_t {
            const auto* a = netlink::find_attr(inner, type);
            std::uint64_t v = 0;
            if (a != nullptr && a->len >= sizeof v) std::memcpy(&v, a->data, sizeof v);
            return v;
        };
        n.delay_ns = get64(TCA_NETEM_LATENCY64);
        n.jitter_ns = get64(TCA_NETEM_JITTER64);
        if (const auto* r = netlink::find_attr(inner, TCA_NETEM_RATE);
            r != nullptr && r->len >= sizeof(tc_netem_rate)) {
            tc_netem_rate rate{};
            std::memcpy(&rate, r->data, sizeof rate);
            n.rate_bytes = rate.rate;
        }
        if (const std::uint64_t r64 = get64(TCA_NETEM_RATE64); r64 > n.rate_bytes)
            n.rate_bytes = r64;
        found = n;
    });
    if (!s.ok()) return s;
    if (malformed) return Status::error(EPROTO, "read qdiscs", "netem options too short");
    return found;
}

}  // namespace ranlab::netfab

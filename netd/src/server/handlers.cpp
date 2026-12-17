#include "server/handlers.hpp"

#include <sys/stat.h>

#include <algorithm>
#include <cerrno>
#include <fstream>
#include <map>
#include <set>
#include <stdexcept>
#include <vector>

#include "capture/pcapng.hpp"
#include "netfab/inventory.hpp"
#include "netfab/link.hpp"
#include "netfab/names.hpp"
#include "netfab/netem.hpp"
#include "netfab/netns.hpp"
#include "netfab/port.hpp"
#include "version.hpp"

namespace ranlab::netd {
namespace {

using nlohmann::json;
constexpr int kProtocol = 1;

// A bad request. Thrown inside handlers, turned into an EINVAL response.
struct BadRequest : std::runtime_error {
    using std::runtime_error::runtime_error;
};

// A Status failure, carried out of a handler.
struct Failed : std::runtime_error {
    explicit Failed(const Status& s) : std::runtime_error(s.message()), code(s.code()) {}
    int code;
};

void check(const Status& s) {
    if (!s.ok()) throw Failed(s);
}

bool is_lab_name(const std::string& s) {
    // ^[a-z]([a-z0-9-]{0,30}[a-z0-9])?$
    if (s.empty() || s.size() > 32 || s.front() < 'a' || s.front() > 'z') return false;
    if (s.back() == '-') return false;
    return std::all_of(s.begin(), s.end(), [](char c) {
        return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-';
    });
}

bool is_iface_name(const std::string& s) {
    // ^[a-zA-Z][a-zA-Z0-9_.-]{0,14}$
    auto alpha = [](char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); };
    if (s.empty() || s.size() > 15 || !alpha(s.front())) return false;
    return std::all_of(s.begin(), s.end(), [&](char c) {
        return alpha(c) || (c >= '0' && c <= '9') || c == '_' || c == '.' || c == '-';
    });
}

void only_fields(const json& args, std::initializer_list<const char*> allowed) {
    for (auto it = args.begin(); it != args.end(); ++it) {
        if (std::none_of(allowed.begin(), allowed.end(),
                         [&](const char* a) { return it.key() == a; })) {
            throw BadRequest("unknown field: " + it.key());
        }
    }
}

std::string name_arg(const json& args, const char* key) {
    if (!args.contains(key) || !args[key].is_string()) {
        throw BadRequest(std::string("missing or non-string field: ") + key);
    }
    const auto v = args[key].get<std::string>();
    if (!is_lab_name(v)) throw BadRequest(std::string("invalid ") + key + ": " + v);
    return v;
}

std::string iface_arg(const json& args) {
    if (!args.contains("iface") || !args["iface"].is_string()) {
        throw BadRequest("missing or non-string field: iface");
    }
    const auto v = args["iface"].get<std::string>();
    if (!is_iface_name(v)) throw BadRequest("invalid iface: " + v);
    return v;
}

long long int_arg(const json& args, const char* key, long long lo, long long hi) {
    if (!args.contains(key) || !args[key].is_number_integer()) {
        throw BadRequest(std::string("missing or non-integer field: ") + key);
    }
    const auto v = args[key].get<long long>();
    if (v < lo || v > hi) {
        throw BadRequest(std::string(key) + " out of range: " + std::to_string(v));
    }
    return v;
}

double number_arg(const json& args, const char* key, double lo, double hi) {
    if (!args[key].is_number()) throw BadRequest(std::string("non-numeric field: ") + key);
    const auto v = args[key].get<double>();
    if (!(v >= lo && v <= hi)) {  // also refuses NaN
        throw BadRequest(std::string(key) + " out of range: " + std::to_string(v));
    }
    return v;
}

netfab::VlanConfig vlan_arg(const json& args) {
    if (!args.contains("mode") || !args["mode"].is_string())
        throw BadRequest("missing field: mode");
    const auto mode = args["mode"].get<std::string>();
    if (mode == "access") {
        if (args.contains("vlans")) throw BadRequest("access ports take vlan, not vlans");
        return netfab::VlanConfig::access(
            static_cast<std::uint16_t>(int_arg(args, "vlan", 1, 4094)));
    }
    if (mode == "trunk") {
        if (args.contains("vlan")) throw BadRequest("trunk ports take vlans, not vlan");
        if (!args.contains("vlans") || !args["vlans"].is_array() || args["vlans"].empty()) {
            throw BadRequest("trunk ports need a non-empty vlans array");
        }
        std::vector<std::uint16_t> vids;
        for (const auto& v : args["vlans"]) {
            if (!v.is_number_integer() || v.get<long long>() < 1 || v.get<long long>() > 4094) {
                throw BadRequest("vlans must be integers 1-4094");
            }
            vids.push_back(static_cast<std::uint16_t>(v.get<long long>()));
        }
        auto cfg = netfab::VlanConfig::trunk(vids);
        if (const Status s = netfab::validate(cfg); !s.ok()) throw BadRequest(s.message());
        return cfg;
    }
    throw BadRequest("mode must be access or trunk");
}

// What port_vlans() reads back when `cfg` is applied.
std::vector<netfab::VlanEntry> expected_vlans(const netfab::VlanConfig& cfg) {
    std::vector<netfab::VlanEntry> out;
    if (cfg.mode == netfab::VlanConfig::Mode::kAccess) {
        out.push_back({cfg.access_vlan, true, true});
    } else {
        for (const auto v : cfg.trunk_vlans) out.push_back({v, false, false});
    }
    std::sort(out.begin(), out.end(),
              [](const netfab::VlanEntry& a, const netfab::VlanEntry& b) { return a.vid < b.vid; });
    return out;
}

bool exists(Context& ctx, const std::string& name) {
    auto l = netfab::get_link(ctx.nl, name);
    if (l.ok()) return true;
    if (l.status().code() == ENODEV) return false;
    throw Failed(l.status());
}

// ---- operations ---------------------------------------------------------------

json op_hello(const json& args) {
    only_fields(args, {});
    const Capabilities c = effective_capabilities();
    return {{"protocol", kProtocol},
            {"version", kVersion},
            {"capabilities",
             {{"net_admin", c.net_admin},
              {"sys_admin", c.sys_admin},
              {"sys_ptrace", c.sys_ptrace},
              {"net_raw", c.net_raw}}}};
}

json op_ensure_switch(const json& args, Context& ctx) {
    only_fields(args, {"lab", "switch"});
    const auto lab = name_arg(args, "lab");
    const auto sw = name_arg(args, "switch");
    const auto br = netfab::bridge_name(lab, sw);
    const bool changed = !exists(ctx, br);
    if (changed) check(ctx.driver.ensure_switch(br, netfab::bridge_alias(lab, sw)));
    return {{"name", br}, {"changed", changed}};
}

json op_delete_switch(const json& args, Context& ctx) {
    only_fields(args, {"lab", "switch"});
    const auto br = netfab::bridge_name(name_arg(args, "lab"), name_arg(args, "switch"));
    const bool changed = exists(ctx, br);
    if (changed) check(ctx.driver.delete_switch(br));
    return {{"name", br}, {"changed", changed}};
}

json op_ensure_port(const json& args, Context& ctx) {
    only_fields(args,
                {"lab", "node", "iface", "switch", "pid", "mtu", "mode", "vlan", "vlans", "state"});
    const auto lab = name_arg(args, "lab");
    const auto node = name_arg(args, "node");
    const auto iface = iface_arg(args);
    const auto sw = name_arg(args, "switch");
    const auto pid = static_cast<pid_t>(int_arg(args, "pid", 2, 0x3fffffff));
    const auto mtu =
        args.contains("mtu") ? static_cast<std::uint32_t>(int_arg(args, "mtu", 68, 65535)) : 1500U;
    const auto vlans = vlan_arg(args);
    bool up = true;
    if (args.contains("state")) {
        if (!args["state"].is_string()) throw BadRequest("state must be up or down");
        const auto st = args["state"].get<std::string>();
        if (st != "up" && st != "down") throw BadRequest("state must be up or down");
        up = st == "up";
    }

    const auto br = netfab::bridge_name(lab, sw);
    const auto port = netfab::port_name(lab, node, iface);
    auto bridge = netfab::get_link(ctx.nl, br);
    if (!bridge.ok()) {
        if (bridge.status().code() == ENODEV) {
            throw Failed(Status::error(ENOENT, "ensure_port " + port,
                                       "switch " + sw + " does not exist; ensure_switch first"));
        }
        throw Failed(bridge.status());
    }

    bool changed = false;
    if (!exists(ctx, port)) {
        auto ns = netfab::Netns::from_pid(pid);
        if (!ns.ok()) throw Failed(ns.status());
        struct stat st{};
        if (::fstat(ns.value().fd(), &st) == 0 && st.st_dev == ctx.own_ns_dev &&
            st.st_ino == ctx.own_ns_ino) {
            throw Failed(Status::error(EPERM, "ensure_port " + port,
                                       "pid " + std::to_string(pid) +
                                           " is in netd's own network namespace, not a node's"));
        }
        check(netfab::create_port(ctx.nl, ns.value(),
                                  {port, iface, mtu, netfab::port_alias(lab, node, iface)}));
        changed = true;
    }

    auto link = netfab::get_link(ctx.nl, port);
    if (!link.ok()) throw Failed(link.status());
    if (link.value().master != bridge.value().index) {
        check(ctx.driver.attach_port(br, port));
        changed = true;
    }
    auto current = netfab::port_vlans(ctx.nl, port);
    if (!current.ok()) throw Failed(current.status());
    if (current.value() != expected_vlans(vlans)) {
        check(ctx.driver.set_port_vlans(port, vlans));
        changed = true;
    }
    if (link.value().up != up) {
        check(netfab::set_link_up(ctx.nl, port, up));
        changed = true;
    }
    return {{"name", port}, {"changed", changed}};
}

// tc netem on the port's host end (traffic going *to* the node). Absent fields
// are 0; all 0 means no impairment, and removes any. Idempotent: read back first.
json op_ensure_impairment(const json& args, Context& ctx) {
    only_fields(args, {"lab", "node", "iface", "delay_us", "jitter_us", "loss_pct", "rate_mbit"});
    const auto port =
        netfab::port_name(name_arg(args, "lab"), name_arg(args, "node"), iface_arg(args));
    constexpr long long kMaxUs = 60'000'000;  // a minute: anything more is a mistake
    auto us = [&](const char* key) {
        return args.contains(key) ? static_cast<std::uint64_t>(int_arg(args, key, 0, kMaxUs)) : 0U;
    };
    auto num = [&](const char* key, double hi) {
        return args.contains(key) ? number_arg(args, key, 0.0, hi) : 0.0;
    };
    const netfab::Netem want = netfab::netem_from(us("delay_us"), us("jitter_us"),
                                                  num("loss_pct", 100.0), num("rate_mbit", 1e6));

    auto link = netfab::get_link(ctx.nl, port);
    if (!link.ok()) {
        if (link.status().code() == ENODEV) {
            throw Failed(Status::error(ENOENT, "ensure_impairment " + port, "no such port"));
        }
        throw Failed(link.status());
    }
    const int index = link.value().index;
    auto have = netfab::read_netem(ctx.nl, index);
    if (!have.ok()) throw Failed(have.status());
    bool changed = false;
    if (want.empty()) {
        if (have.value().has_value()) {
            check(netfab::clear_root_qdisc(ctx.nl, index));
            changed = true;
        }
    } else if (!have.value().has_value() || *have.value() != want) {
        check(netfab::set_netem(ctx.nl, index, want));
        changed = true;
    }
    return {{"name", port}, {"changed", changed}};
}

json op_delete_port(const json& args, Context& ctx) {
    only_fields(args, {"lab", "node", "iface"});
    const auto port =
        netfab::port_name(name_arg(args, "lab"), name_arg(args, "node"), iface_arg(args));
    ctx.captures.erase(port);  // stop capturing first: the worker would stop anyway
    const bool changed = exists(ctx, port);
    if (changed) check(netfab::delete_port(ctx.nl, port));
    return {{"name", port}, {"changed", changed}};
}

std::vector<netfab::LinkInfo> owned_links(Context& ctx, const std::string& prefix) {
    auto all = netfab::list_links(ctx.nl);
    if (!all.ok()) throw Failed(all.status());
    std::vector<netfab::LinkInfo> out;
    for (auto& l : all.value()) {
        // Both checks: the alias says "ours", the rl* name says "allowed to touch".
        if (l.alias.rfind(prefix, 0) == 0 && netfab::is_managed_name(l.name)) out.push_back(l);
    }
    return out;
}

json op_list(const json& args, Context& ctx) {
    only_fields(args, {"lab"});
    const std::string prefix =
        args.contains("lab") ? "ranlab:" + name_arg(args, "lab") + "/" : "ranlab:";
    auto all = netfab::list_links(ctx.nl);
    if (!all.ok()) throw Failed(all.status());
    std::map<int, std::string> names;
    for (const auto& l : all.value()) names[l.index] = l.name;
    json links = json::array();
    for (const auto& l : owned_links(ctx, prefix)) {
        links.push_back({{"name", l.name},
                         {"alias", l.alias},
                         {"kind", l.kind},
                         {"master", l.master != 0 ? names[l.master] : ""},
                         {"up", l.up},
                         {"mtu", l.mtu}});
    }
    return {{"links", links}};
}

json op_teardown(const json& args, Context& ctx) {
    only_fields(args, {"lab"});
    const auto lab = name_arg(args, "lab");
    auto links = owned_links(ctx, "ranlab:" + lab + "/");
    // Ports before bridges: deleting a bridge with ports attached works too, but
    // this order never leaves a port pointing at a missing master mid-way.
    std::stable_partition(links.begin(), links.end(),
                          [](const netfab::LinkInfo& l) { return l.kind != "bridge"; });
    for (auto it = ctx.captures.begin(); it != ctx.captures.end();) {
        it = it->second.lab == lab ? ctx.captures.erase(it) : std::next(it);
    }
    json deleted = json::array();
    for (const auto& l : links) {
        check(netfab::delete_link(ctx.nl, l.name));
        deleted.push_back(l.name);
    }
    return {{"deleted", deleted}};
}

// capture_start: make sure a worker is capturing the port. Idempotent; restarts a
// worker that stopped (its port was deleted and created again).
json op_capture_start(const json& args, Context& ctx) {
    only_fields(args, {"lab", "node", "iface"});
    const auto lab = name_arg(args, "lab");
    const auto node = name_arg(args, "node");
    const auto iface = iface_arg(args);
    const auto port = netfab::port_name(lab, node, iface);
    auto it = ctx.captures.find(port);
    if (it != ctx.captures.end() && it->second.worker->running()) {
        return {{"name", port}, {"changed", false}};
    }
    // Only a port netd made, with its alias: never capture an arbitrary interface.
    // (The exact alias: a prefix match would let "eth1" find "eth10".)
    const auto alias = netfab::port_alias(lab, node, iface);
    const auto owned = owned_links(ctx, alias);
    if (std::none_of(owned.begin(), owned.end(), [&](const netfab::LinkInfo& l) {
            return l.name == port && l.alias == alias;
        })) {
        throw Failed(Status::error(ENOENT, "capture " + port, "no such ranlab port"));
    }
    // A stopped worker and its ring go first: the ring's destructor removes the
    // port's directory, which the new ring is about to use.
    ctx.captures.erase(port);
    std::unique_ptr<capture::PcapRing> ring;
    if (!ctx.capture_dir.empty()) {
        auto r = capture::PcapRing::open(
            ctx.capture_dir + "/" + port,
            capture::pcapng::file_header(port, alias, 262144,
                                         std::string("ranlab-netd ") + kVersion),
            {});
        if (!r.ok()) throw Failed(r.status());
        ring = std::move(r).value();
    }
    auto worker = capture::Worker::start(port, {}, std::move(ring));
    if (!worker.ok()) throw Failed(worker.status());
    ctx.captures[port] = Context::CapturedPort{lab, node, iface, std::move(worker).value()};
    return {{"name", port}, {"changed", true}};
}

json op_capture_stop(const json& args, Context& ctx) {
    only_fields(args, {"lab", "node", "iface"});
    const auto port =
        netfab::port_name(name_arg(args, "lab"), name_arg(args, "node"), iface_arg(args));
    return {{"name", port}, {"changed", ctx.captures.erase(port) > 0}};
}

// capture_window: the port's pcapng ring, as file descriptors (sent with the
// response, oldest segment first) and how many bytes of each to read.
json op_capture_window(const json& args, Context& ctx) {
    only_fields(args, {"lab", "node", "iface"});
    const auto port =
        netfab::port_name(name_arg(args, "lab"), name_arg(args, "node"), iface_arg(args));
    const auto it = ctx.captures.find(port);
    if (it == ctx.captures.end()) {
        throw Failed(Status::error(ENOENT, "capture window " + port, "port is not captured"));
    }
    const auto* ring = it->second.worker->pcap();
    if (ring == nullptr) {
        throw Failed(Status::error(ENODATA, "capture window " + port, "netd keeps no pcap rings"));
    }
    json segments = json::array();
    for (const auto& piece : ring->snapshot()) {
        ctx.outgoing_fds.push_back(piece.fd);
        segments.push_back({{"bytes", piece.bytes}});
    }
    return {{"name", port}, {"segments", segments}};
}

// Cumulative counters since each worker started; the API turns them into rates.
json op_capture_stats(const json& args, Context& ctx) {
    only_fields(args, {"lab"});
    const std::string lab = args.contains("lab") ? name_arg(args, "lab") : "";
    json ports = json::array();
    for (const auto& [name, p] : ctx.captures) {
        if (!lab.empty() && p.lab != lab) continue;
        json entry = p.worker->snapshot().to_json();
        entry["name"] = name;
        entry["lab"] = p.lab;
        entry["node"] = p.node;
        entry["iface"] = p.iface;
        entry["running"] = p.worker->running();
        entry["error"] = p.worker->error();
        if (const auto* ring = p.worker->pcap(); ring != nullptr) {
            entry["pcap"] = {
                {"bytes", ring->bytes()}, {"segments", ring->segments()}, {"error", ring->error()}};
        } else {
            entry["pcap"] = nullptr;
        }
        ports.push_back(std::move(entry));
    }
    return {{"ports", ports}};
}

}  // namespace

Context::Context(netlink::Socket& host_nl) : nl(host_nl), driver(host_nl) {
    struct stat st{};
    if (::stat("/proc/thread-self/ns/net", &st) == 0) {
        own_ns_dev = st.st_dev;
        own_ns_ino = st.st_ino;
    }
}

std::string errno_name(int err) {
    switch (err) {
        case EPERM:
            return "EPERM";
        case ENOENT:
            return "ENOENT";
        case ESRCH:
            return "ESRCH";
        case EACCES:
            return "EACCES";
        case EBUSY:
            return "EBUSY";
        case EEXIST:
            return "EEXIST";
        case ENODEV:
            return "ENODEV";
        case EINVAL:
            return "EINVAL";
        case ENOSYS:
            return "ENOSYS";
        case EBADMSG:
            return "EBADMSG";
        case EOPNOTSUPP:
            return "EOPNOTSUPP";
        case ERANGE:
            return "ERANGE";
        case ENOBUFS:
            return "ENOBUFS";
        default:
            return "E" + std::to_string(err);
    }
}

json error_response(const json& id, int err, const std::string& message) {
    return {{"id", id},
            {"ok", false},
            {"error", {{"code", errno_name(err)}, {"errno", err}, {"message", message}}}};
}

json handle_request(const json& request, Context& ctx) {
    json id = nullptr;
    try {
        if (!request.is_object())
            return error_response(id, EINVAL, "request must be a JSON object");
        if (request.contains("id")) id = request["id"];
        if (!id.is_number_unsigned() && !id.is_number_integer()) {
            return error_response(nullptr, EINVAL, "request needs an integer id");
        }
        if (!request.contains("op") || !request["op"].is_string()) {
            return error_response(id, EINVAL, "request needs an op");
        }
        const auto op = request["op"].get<std::string>();
        const json args = request.contains("args") ? request["args"] : json::object();
        if (!args.is_object()) return error_response(id, EINVAL, "args must be an object");

        json result;
        if (op == "hello")
            result = op_hello(args);
        else if (op == "ensure_switch")
            result = op_ensure_switch(args, ctx);
        else if (op == "delete_switch")
            result = op_delete_switch(args, ctx);
        else if (op == "ensure_port")
            result = op_ensure_port(args, ctx);
        else if (op == "delete_port")
            result = op_delete_port(args, ctx);
        else if (op == "ensure_impairment")
            result = op_ensure_impairment(args, ctx);
        else if (op == "list")
            result = op_list(args, ctx);
        else if (op == "teardown")
            result = op_teardown(args, ctx);
        else if (op == "capture_start")
            result = op_capture_start(args, ctx);
        else if (op == "capture_stop")
            result = op_capture_stop(args, ctx);
        else if (op == "capture_stats")
            result = op_capture_stats(args, ctx);
        else if (op == "capture_window")
            result = op_capture_window(args, ctx);
        else
            return error_response(id, ENOSYS, "unknown op: " + op);
        return {{"id", id}, {"ok", true}, {"result", result}};
    } catch (const BadRequest& e) {
        return error_response(id, EINVAL, e.what());
    } catch (const Failed& e) {
        return error_response(id, e.code, e.what());
    } catch (const json::exception& e) {
        return error_response(id, EINVAL, std::string("bad request: ") + e.what());
    } catch (const std::exception& e) {
        return error_response(id, EBADMSG, std::string("internal error: ") + e.what());
    }
}

Capabilities effective_capabilities() {
    Capabilities c;
    std::ifstream f("/proc/self/status");
    std::string line;
    while (std::getline(f, line)) {
        if (line.rfind("CapEff:", 0) != 0) continue;
        const unsigned long long bits = std::stoull(line.substr(7), nullptr, 16);
        auto has = [&](int cap) { return ((bits >> cap) & 1ULL) != 0; };
        c.net_admin = has(12);   // CAP_NET_ADMIN
        c.sys_ptrace = has(19);  // CAP_SYS_PTRACE
        c.sys_admin = has(21);   // CAP_SYS_ADMIN
        c.net_raw = has(13);     // CAP_NET_RAW
    }
    return c;
}

}  // namespace ranlab::netd

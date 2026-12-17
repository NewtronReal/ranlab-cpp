// Request handlers: one JSON request in, one JSON response out (proto/netd.md).
#pragma once

#include <sys/types.h>

#include <map>
#include <memory>
#include <nlohmann/json.hpp>
#include <string>
#include <vector>

#include "capture/worker.hpp"
#include "netfab/switch_driver.hpp"
#include "netlink/socket.hpp"

namespace ranlab::netd {

struct Context {
    explicit Context(netlink::Socket& host_nl);

    netlink::Socket& nl;  // in the host namespace, where bridges and host ends live
    netfab::LinuxBridgeDriver driver;
    // netd's own network namespace, to refuse "create the node end on the host".
    dev_t own_ns_dev = 0;
    ino_t own_ns_ino = 0;

    // Capture workers by host port name. Only the server thread touches the map;
    // each worker has its own thread and locks its own counters.
    struct CapturedPort {
        std::string lab, node, iface;
        std::unique_ptr<capture::Worker> worker;
    };
    std::map<std::string, CapturedPort> captures;
    // Where capture_start puts each port's pcapng ring (one directory per port).
    // Empty: no rings, counters only (the handler unit tests).
    std::string capture_dir;
    // File descriptors to send with the current response (SCM_RIGHTS). The
    // server sends and closes them; a handler only fills this.
    std::vector<int> outgoing_fds;
};

// Never throws: every failure becomes an error response.
nlohmann::json handle_request(const nlohmann::json& request, Context& ctx);

nlohmann::json error_response(const nlohmann::json& id, int err, const std::string& message);

// "EPERM" for EPERM, ...; "E<number>" for codes without a name here.
std::string errno_name(int err);

struct Capabilities {
    bool net_admin = false;
    bool sys_admin = false;
    bool sys_ptrace = false;
    bool net_raw = false;
};
// The calling process's effective capabilities (from /proc/self/status).
Capabilities effective_capabilities();

}  // namespace ranlab::netd

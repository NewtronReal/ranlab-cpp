// The switch abstraction. The lab reconciler talks to a SwitchDriver, never to a
// particular switch technology, so an Open vSwitch driver can be added later
// without touching the rest of netd.
#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include "common/status.hpp"
#include "netlink/socket.hpp"

namespace ranlab::netfab {

struct VlanConfig {
    enum class Mode { kAccess, kTrunk };
    Mode mode = Mode::kAccess;
    std::uint16_t access_vlan = 0;           // kAccess: the one VLAN, untagged
    std::vector<std::uint16_t> trunk_vlans;  // kTrunk: VLANs carried tagged

    static VlanConfig access(std::uint16_t vid) { return {Mode::kAccess, vid, {}}; }
    static VlanConfig trunk(std::vector<std::uint16_t> vids) {
        return {Mode::kTrunk, 0, std::move(vids)};
    }
};

// Checks VLAN IDs (1-4094) and the shape of the config.
Status validate(const VlanConfig& cfg);

class SwitchDriver {
  public:
    virtual ~SwitchDriver() = default;  // deleting through a base pointer is safe

    // Creates the switch if missing (idempotent) and labels it with `alias`.
    virtual Status ensure_switch(const std::string& name, const std::string& alias) = 0;
    // Removes the switch (idempotent).
    virtual Status delete_switch(const std::string& name) = 0;
    // Plugs a host-side port into the switch.
    virtual Status attach_port(const std::string& sw, const std::string& port) = 0;
    // Replaces the port's VLAN membership with `cfg`.
    virtual Status set_port_vlans(const std::string& port, const VlanConfig& cfg) = 0;
};

// The Linux bridge implementation, over rtnetlink.
class LinuxBridgeDriver final : public SwitchDriver {
  public:
    explicit LinuxBridgeDriver(netlink::Socket& nl) : nl_(nl) {}

    Status ensure_switch(const std::string& name, const std::string& alias) override;
    Status delete_switch(const std::string& name) override;
    Status attach_port(const std::string& sw, const std::string& port) override;
    Status set_port_vlans(const std::string& port, const VlanConfig& cfg) override;

  private:
    netlink::Socket& nl_;
};

}  // namespace ranlab::netfab

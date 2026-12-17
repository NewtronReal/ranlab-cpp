// Request validation. Every case here is rejected before netd touches the kernel,
// so these run as a normal user with no namespaces.
#include "server/handlers.hpp"

#include <gtest/gtest.h>

#include <cerrno>
#include <memory>

namespace ranlab::netd {
namespace {

using nlohmann::json;

class Handlers : public ::testing::Test {
  protected:
    void SetUp() override {
        auto s = netlink::Socket::open();
        ASSERT_TRUE(s.ok()) << s.status().message();
        nl_ = std::make_unique<netlink::Socket>(std::move(s).value());
        ctx_ = std::make_unique<Context>(*nl_);
    }
    json call(const json& req) { return handle_request(req, *ctx_); }
    // Asserts an error with `code` whose message contains `text`.
    void expect_error(const json& req, const char* code, const std::string& text = "") {
        const json r = call(req);
        ASSERT_FALSE(r.value("ok", true)) << r.dump();
        EXPECT_EQ(r["error"]["code"], code) << r.dump();
        EXPECT_NE(r["error"]["message"].get<std::string>().find(text), std::string::npos)
            << r.dump();
    }
    static json port_args() {
        return {{"lab", "lab"}, {"node", "ru1"},    {"iface", "fh0"}, {"switch", "sw0"},
                {"pid", 1234},  {"mode", "access"}, {"vlan", 100}};
    }
    std::unique_ptr<netlink::Socket> nl_;
    std::unique_ptr<Context> ctx_;
};

TEST_F(Handlers, HelloReportsProtocolAndEchoesId) {
    const json r = call({{"id", 42}, {"op", "hello"}, {"args", json::object()}});
    ASSERT_TRUE(r["ok"]) << r.dump();
    EXPECT_EQ(r["id"], 42);
    EXPECT_EQ(r["result"]["protocol"], 1);
    EXPECT_TRUE(r["result"]["capabilities"].contains("net_admin"));
}

TEST_F(Handlers, MalformedRequests) {
    expect_error(json::array(), "EINVAL", "JSON object");
    expect_error({{"op", "hello"}}, "EINVAL", "integer id");
    expect_error({{"id", "x"}, {"op", "hello"}}, "EINVAL", "integer id");
    expect_error({{"id", 1}}, "EINVAL", "needs an op");
    expect_error({{"id", 1}, {"op", "hello"}, {"args", 3}}, "EINVAL", "args");
    expect_error({{"id", 1}, {"op", "format_disk"}}, "ENOSYS", "unknown op");
    expect_error({{"id", 1}, {"op", "hello"}, {"args", {{"x", 1}}}}, "EINVAL", "unknown field: x");
}

TEST_F(Handlers, NamesAreValidated) {
    for (const char* bad : {"", "Lab", "lab_1", "-lab", "lab-", "a/b", "0lab"}) {
        expect_error(
            {{"id", 1}, {"op", "ensure_switch"}, {"args", {{"lab", bad}, {"switch", "sw0"}}}},
            "EINVAL", "invalid lab");
    }
    expect_error({{"id", 1}, {"op", "ensure_switch"}, {"args", {{"lab", "x"}}}}, "EINVAL",
                 "switch");
    auto a = port_args();
    a["iface"] = "fh0/../eth0";
    expect_error({{"id", 1}, {"op", "ensure_port"}, {"args", a}}, "EINVAL", "invalid iface");
    a["iface"] = "averyveryverylongname";
    expect_error({{"id", 1}, {"op", "ensure_port"}, {"args", a}}, "EINVAL", "invalid iface");
}

TEST_F(Handlers, ThereIsNoWayToNameAHostInterface) {
    auto a = port_args();
    a["host_name"] = "eth0";
    expect_error({{"id", 1}, {"op", "ensure_port"}, {"args", a}}, "EINVAL",
                 "unknown field: host_name");
    expect_error({{"id", 1},
                  {"op", "delete_port"},
                  {"args", {{"lab", "l"}, {"node", "n"}, {"iface", "f"}, {"name", "eth0"}}}},
                 "EINVAL", "unknown field");
}

TEST_F(Handlers, PortFieldRanges) {
    auto a = port_args();
    a["pid"] = 1;  // init: never a node
    expect_error({{"id", 1}, {"op", "ensure_port"}, {"args", a}}, "EINVAL", "pid out of range");
    a = port_args();
    a["mtu"] = 67;
    expect_error({{"id", 1}, {"op", "ensure_port"}, {"args", a}}, "EINVAL", "mtu out of range");
    a = port_args();
    a["vlan"] = 4095;
    expect_error({{"id", 1}, {"op", "ensure_port"}, {"args", a}}, "EINVAL", "vlan out of range");
    a = port_args();
    a["vlans"] = {1, 2};
    expect_error({{"id", 1}, {"op", "ensure_port"}, {"args", a}}, "EINVAL", "not vlans");
    a = port_args();
    a["mode"] = "trunk";
    a.erase("vlan");
    a["vlans"] = {10, 10};
    expect_error({{"id", 1}, {"op", "ensure_port"}, {"args", a}}, "EINVAL", "listed twice");
    a["vlans"] = json::array();
    expect_error({{"id", 1}, {"op", "ensure_port"}, {"args", a}}, "EINVAL", "non-empty");
    a = port_args();
    a["state"] = "sideways";
    expect_error({{"id", 1}, {"op", "ensure_port"}, {"args", a}}, "EINVAL", "state");
}

TEST_F(Handlers, ImpairmentFieldRanges) {
    const json base = {{"lab", "lab"}, {"node", "ru1"}, {"iface", "fh0"}};
    auto req = [&](const char* key, const json& v) {
        json a = base;
        a[key] = v;
        return json{{"id", 1}, {"op", "ensure_impairment"}, {"args", a}};
    };
    expect_error(req("delay_us", -1), "EINVAL", "delay_us out of range");
    expect_error(req("delay_us", 60'000'001), "EINVAL", "delay_us out of range");
    expect_error(req("delay_us", 1.5), "EINVAL", "non-integer field: delay_us");
    expect_error(req("jitter_us", -5), "EINVAL", "jitter_us out of range");
    expect_error(req("loss_pct", 100.5), "EINVAL", "loss_pct out of range");
    expect_error(req("loss_pct", "1%"), "EINVAL", "non-numeric field: loss_pct");
    expect_error(req("rate_mbit", -1), "EINVAL", "rate_mbit out of range");
    expect_error(req("burst", 1), "EINVAL", "burst");
    expect_error(req("iface", "eth0; rm"), "EINVAL", "invalid iface");
}

TEST(ErrnoName, KnownAndUnknown) {
    EXPECT_EQ(errno_name(EPERM), "EPERM");
    EXPECT_EQ(errno_name(ENOSYS), "ENOSYS");
    EXPECT_EQ(errno_name(9999), "E9999");
}

}  // namespace
}  // namespace ranlab::netd

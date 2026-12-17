#include "cli.hpp"

namespace ranlab::netd {

std::string usage() {
    return "usage: ranlab-netd [--socket PATH] [--capture-dir DIR] [--allow-uid UID]...\n"
           "       ranlab-netd --version\n"
           "       ranlab-netd --help\n"
           "\n"
           "The privileged ranlab network daemon. It listens on a Unix socket for\n"
           "requests from ranlab-api and manages veths, bridges, VLANs and capture.\n"
           "\n"
           "  --socket PATH     socket to listen on (default /run/ranlab/netd.sock)\n"
           "  --allow-uid UID   also serve this uid (root and netd's own uid always may)\n"
           "  --capture-dir DIR pcapng rings, one directory per port\n"
           "                    (default: capture/ next to the socket)\n";
}

ParseResult parse_args(const std::vector<std::string>& args) {
    ParseResult result;
    for (std::size_t i = 0; i < args.size(); ++i) {
        const std::string& arg = args[i];
        if (arg == "--version" || arg == "-V") {
            result.options.action = Action::kVersion;
        } else if (arg == "--help" || arg == "-h") {
            result.options.action = Action::kHelp;
        } else if (arg == "--socket") {
            if (i + 1 >= args.size() || args[i + 1].empty()) {
                result.error = "--socket needs a path";
                return result;
            }
            result.options.socket_path = args[++i];
        } else if (arg == "--capture-dir") {
            if (i + 1 >= args.size() || args[i + 1].empty()) {
                result.error = "--capture-dir needs a path";
                return result;
            }
            result.options.capture_dir = args[++i];
        } else if (arg == "--allow-uid") {
            // Digits only: std::stoul would accept " 12", "12abc" and "-1".
            const std::string v = i + 1 < args.size() ? args[i + 1] : "";
            if (v.empty() || v.size() > 9 ||
                v.find_first_not_of("0123456789") != std::string::npos) {
                result.error = "--allow-uid needs a numeric uid";
                return result;
            }
            result.options.allow_uids.push_back(static_cast<unsigned>(std::stoul(v)));
            ++i;
        } else {
            result.error = "unknown argument: " + arg;
            return result;
        }
    }
    return result;
}

}  // namespace ranlab::netd

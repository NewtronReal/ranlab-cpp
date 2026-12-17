#include "cli.hpp"

namespace ranlab::netd {

std::string usage() {
    return "usage: ranlab-netd [--socket PATH]\n"
           "       ranlab-netd --version\n"
           "       ranlab-netd --help\n"
           "\n"
           "The privileged ranlab network daemon. It listens on a Unix socket for\n"
           "requests from ranlab-api and manages veths, bridges, VLANs and capture.\n"
           "\n"
           "  --socket PATH   socket to listen on (default /run/ranlab/netd.sock)\n";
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
        } else {
            result.error = "unknown argument: " + arg;
            return result;
        }
    }
    return result;
}

}  // namespace ranlab::netd

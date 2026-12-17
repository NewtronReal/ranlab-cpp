// The Unix-socket server: accepts ranlab-api connections and answers requests.
#pragma once

#include <string>
#include <vector>

namespace ranlab::netd {

struct ServerOptions {
    std::string socket_path;
    std::vector<unsigned> allow_uids;
};

// Runs until SIGINT or SIGTERM. Returns the process exit code.
int run_server(const ServerOptions& options);

}  // namespace ranlab::netd

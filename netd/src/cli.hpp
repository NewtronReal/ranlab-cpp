// Command-line parsing for ranlab-netd.
//
// Kept apart from main() so tests can call it with any arguments and check the
// result, without starting a process or touching the network.
#pragma once

#include <string>
#include <vector>

namespace ranlab::netd {

// Exit codes, the same convention as the Python CLI.
inline constexpr int kExitOk = 0;
inline constexpr int kExitError = 1;  // ran, but something failed
inline constexpr int kExitUsage = 2;  // the command line itself is wrong

// What the command line asked for.
enum class Action {
    kRun,      // start the daemon (from Phase 12)
    kVersion,  // print the version and exit
    kHelp,     // print usage and exit
};

struct Options {
    Action action = Action::kRun;
    // Unix socket ranlab-api connects to.
    std::string socket_path = "/run/ranlab/netd.sock";
    // Extra uids allowed to connect, besides root and netd's own uid.
    std::vector<unsigned> allow_uids;
    // Where the per-port pcapng rings live. Empty: "capture" next to the socket.
    std::string capture_dir;
};

// Result of parsing: either options, or an error message for the user.
struct ParseResult {
    Options options;
    std::string error;  // empty means success

    bool ok() const { return error.empty(); }
};

// Parses arguments, not including the program name (argv[0]).
ParseResult parse_args(const std::vector<std::string>& args);

// The --help text.
std::string usage();

}  // namespace ranlab::netd

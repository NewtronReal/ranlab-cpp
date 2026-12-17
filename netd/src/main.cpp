// ranlab-netd entry point. Kept thin: parse, act, return an exit code.
#include <iostream>
#include <string>
#include <vector>

#include "cli.hpp"
#include "server/server.hpp"
#include "version.hpp"

int main(int argc, char* argv[]) {
    using namespace ranlab::netd;

    // Copy argv (minus the program name) into a vector: from here on we work
    // with std::string instead of raw char pointers.
    const std::vector<std::string> args(argv + 1, argv + argc);
    const ParseResult parsed = parse_args(args);
    if (!parsed.ok()) {
        std::cerr << "ranlab-netd: " << parsed.error << "\n\n" << usage();
        return kExitUsage;
    }

    switch (parsed.options.action) {
        case Action::kVersion:
            std::cout << "ranlab-netd " << kVersion << "\n";
            return kExitOk;
        case Action::kHelp:
            std::cout << usage();
            return kExitOk;
        case Action::kRun:
            return run_server({parsed.options.socket_path, parsed.options.allow_uids,
                               parsed.options.capture_dir});
    }
    return kExitError;  // unreachable; keeps -Wreturn-type quiet on every compiler
}

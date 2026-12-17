# Phase 4b: netd C++ skeleton

## What was built
`netd/`: CMake project for `ranlab-netd` (C++17), argument parsing in the `netd_core`
static library, a thin `main.cpp`, GoogleTest tests, presets (`dev` = Debug + ASan +
UBSan, `release`), `.clang-format`, and `make netd` / `make netd-test`.

## Concepts
- **Targets and visibility:** `PUBLIC` (me and my users), `PRIVATE` (only me),
  `INTERFACE` (only my users). Warnings live on an `INTERFACE` target so they apply to
  our code, not GoogleTest's.
- **Out-of-source builds** in `build/`; **presets** give everyone the same configuration.
- **`FetchContent` with `FIND_PACKAGE_ARGS`:** use the system library if installed,
  otherwise download a pinned, SHA-256-checked release.
- **`configure_file`** generates `version.hpp` from `git describe --match "v*"`.
- **Sanitizers:** ASan (out-of-bounds, use-after-free), UBSan (undefined behaviour).
- **Errors as values** (`ParseResult{options, error}`) instead of exceptions.

## Problems hit
- `git describe` named the version after the old Go tag; now only `v*` tags count.
- `$?` after `| head` is `head`'s exit code, not the program's.
- clang-format puts a file's own header first, recognised by name: tests are `*_test.cpp`.

## Debugging
- Configure/build/test by hand: `cd netd && cmake --preset dev && cmake --build --preset dev && ctest --preset dev`.
- One test: `build/netd-dev/netd_tests --gtest_filter='ParseArgs.*'`.
- See the real compiler command: `cmake --build --preset dev -- -v`.
- Sanitizer report: the program aborts with a stack trace naming the bad access; build
  with the `dev` preset to get it.
- Stale configuration: `rm -rf build/netd-dev` and configure again.

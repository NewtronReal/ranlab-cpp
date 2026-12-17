# ranlab-netd: the privileged half of ranlab (docs/adr/0002-cpp-python-split.md).
cmake_minimum_required(VERSION 3.24)
project(ranlab-netd LANGUAGES CXX)

# ---------- language and build options ----------
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)   # fail instead of silently using an older standard
set(CMAKE_CXX_EXTENSIONS OFF)         # -std=c++17, not -std=gnu++17
set(CMAKE_EXPORT_COMPILE_COMMANDS ON) # compile_commands.json for clang-tidy and editors

option(RANLAB_WERROR   "Treat compiler warnings as errors" ON)
option(RANLAB_SANITIZE "Build with AddressSanitizer and UndefinedBehaviorSanitizer" OFF)
option(RANLAB_TESTS    "Build the unit tests" ON)

# Warnings live on an INTERFACE target that every ranlab target links to, so
# they apply to our code only, never to third-party code like GoogleTest.
add_library(ranlab_warnings INTERFACE)
target_compile_options(ranlab_warnings INTERFACE
  -Wall -Wextra -Wpedantic -Wshadow -Wconversion -Wsign-conversion
  -Wnon-virtual-dtor -Wold-style-cast -Wcast-align -Wnull-dereference
  $<$<BOOL:${RANLAB_WERROR}>:-Werror>)

if(RANLAB_SANITIZE)
  add_compile_options(-fsanitize=address,undefined -fno-omit-frame-pointer)
  add_link_options(-fsanitize=address,undefined)
endif()

# ---------- version from git ----------
# -DRANLAB_VERSION=1.2.3 wins: image builds have no .git to ask.
if(NOT RANLAB_VERSION)
  find_package(Git QUIET)
  set(RANLAB_VERSION "dev")
  if(GIT_FOUND)
    execute_process(
      COMMAND ${GIT_EXECUTABLE} describe --tags --match "v*" --always --dirty
      WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
      OUTPUT_VARIABLE RANLAB_VERSION OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
  endif()
endif()
configure_file(src/version.hpp.in ${CMAKE_CURRENT_BINARY_DIR}/generated/version.hpp @ONLY)

# ---------- the code ----------
# Everything except main() goes in a static library, so the tests can link it.
# nlohmann/json, header-only. Pinned by hash: the 3.12.0 release tarball, whose
# PGP signature was checked against the maintainer's key (7971 67AE ... AE25 1B69).
include(FetchContent)
FetchContent_Declare(nlohmann_json
  URL https://github.com/nlohmann/json/releases/download/v3.12.0/json.tar.xz
  URL_HASH SHA256=42f6e95cad6ec532fd372391373363b62a14af6d771056dbfc86160e6dfff7aa
  FIND_PACKAGE_ARGS 3.12 NAMES nlohmann_json)
FetchContent_MakeAvailable(nlohmann_json)

add_library(netd_core STATIC
  src/cli.cpp
  src/netlink/message.cpp
  src/netlink/socket.cpp
  src/netfab/names.cpp
  src/netfab/link.cpp
  src/netfab/netns.cpp
  src/netfab/port.cpp
  src/netfab/switch_driver.cpp
  src/netfab/inventory.cpp
  src/netfab/netem.cpp
  src/netlink/attr.cpp
  src/ipc/frame.cpp
  src/capture/counters.cpp
  src/capture/pcapng.cpp
  src/capture/pcap_ring.cpp
  src/capture/worker.cpp
  src/server/handlers.cpp
  src/server/server.cpp)
target_include_directories(netd_core PUBLIC src ${CMAKE_CURRENT_BINARY_DIR}/generated)
find_package(Threads REQUIRED)  # capture workers are threads
target_link_libraries(netd_core PUBLIC nlohmann_json::nlohmann_json Threads::Threads
  PRIVATE ranlab_warnings)

add_executable(ranlab-netd src/main.cpp)
target_link_libraries(ranlab-netd PRIVATE netd_core ranlab_warnings)

# ---------- tests ----------
if(RANLAB_TESTS)
  enable_testing()
  # Use the system GoogleTest if installed (dnf install gtest-devel), otherwise
  # download a pinned release. FIND_PACKAGE_ARGS makes FetchContent try
  # find_package first.
  include(FetchContent)
  FetchContent_Declare(googletest
    URL https://github.com/google/googletest/releases/download/v1.17.0/googletest-1.17.0.tar.gz
    URL_HASH SHA256=65fab701d9829d38cb77c14acdc431d2108bfdbf8979e40eb8ae567edf10b27c
    FIND_PACKAGE_ARGS NAMES GTest)
  set(INSTALL_GTEST OFF CACHE BOOL "" FORCE)
  FetchContent_MakeAvailable(googletest)

  add_executable(netd_tests tests/cli_test.cpp tests/names_test.cpp tests/message_test.cpp
    tests/frame_test.cpp tests/handlers_test.cpp tests/counters_test.cpp
    tests/pcapng_test.cpp)
  target_link_libraries(netd_tests PRIVATE netd_core ranlab_warnings GTest::gtest_main)
  include(GoogleTest)
  gtest_discover_tests(netd_tests)  # one ctest entry per TEST(), not one per binary

  # Integration tests talk to the real kernel. They run inside a private user +
  # network namespace, where they have CAP_NET_ADMIN without being root.
  add_executable(netd_integration_tests
    tests/integration/link_integration_test.cpp
    tests/integration/port_integration_test.cpp
    tests/integration/vlan_integration_test.cpp
    tests/integration/inventory_integration_test.cpp
    tests/integration/capture_integration_test.cpp
    tests/integration/netem_integration_test.cpp
    tests/integration/runtime_integration_test.cpp)
  target_link_libraries(netd_integration_tests PRIVATE netd_core ranlab_warnings GTest::gtest_main)
  find_program(UNSHARE unshare REQUIRED)
  add_test(NAME integration
           COMMAND ${UNSHARE} --user --map-root-user --net $<TARGET_FILE:netd_integration_tests>)
  set_tests_properties(integration PROPERTIES LABELS integration)
endif()

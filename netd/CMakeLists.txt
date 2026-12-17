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
find_package(Git QUIET)
set(RANLAB_VERSION "dev")
if(GIT_FOUND)
  execute_process(
    COMMAND ${GIT_EXECUTABLE} describe --tags --match "v*" --always --dirty
    WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
    OUTPUT_VARIABLE RANLAB_VERSION OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
endif()
configure_file(src/version.hpp.in ${CMAKE_CURRENT_BINARY_DIR}/generated/version.hpp @ONLY)

# ---------- the code ----------
# Everything except main() goes in a static library, so the tests can link it.
add_library(netd_core STATIC
  src/cli.cpp
  src/netlink/message.cpp
  src/netlink/socket.cpp
  src/netfab/names.cpp
  src/netfab/link.cpp
  src/netfab/netns.cpp
  src/netfab/port.cpp
  src/netfab/switch_driver.cpp)
target_include_directories(netd_core PUBLIC src ${CMAKE_CURRENT_BINARY_DIR}/generated)
target_link_libraries(netd_core PRIVATE ranlab_warnings)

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

  add_executable(netd_tests tests/cli_test.cpp tests/names_test.cpp tests/message_test.cpp)
  target_link_libraries(netd_tests PRIVATE netd_core ranlab_warnings GTest::gtest_main)
  include(GoogleTest)
  gtest_discover_tests(netd_tests)  # one ctest entry per TEST(), not one per binary

  # Integration tests talk to the real kernel. They run inside a private user +
  # network namespace, where they have CAP_NET_ADMIN without being root.
  add_executable(netd_integration_tests
    tests/integration/link_integration_test.cpp
    tests/integration/port_integration_test.cpp
    tests/integration/vlan_integration_test.cpp)
  target_link_libraries(netd_integration_tests PRIVATE netd_core ranlab_warnings GTest::gtest_main)
  find_program(UNSHARE unshare REQUIRED)
  add_test(NAME integration
           COMMAND ${UNSHARE} --user --map-root-user --net $<TARGET_FILE:netd_integration_tests>)
  set_tests_properties(integration PROPERTIES LABELS integration)
endif()

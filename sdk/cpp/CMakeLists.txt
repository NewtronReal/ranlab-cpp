# ranlab node SDK for C/C++: a C ABI (include/ranlab/ranlab.h) implemented in
# C++17, plus a header-only C++ API (include/ranlab/node.hpp).
cmake_minimum_required(VERSION 3.24)
project(ranlab-sdk VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(RANLAB_SDK_WERROR "Treat warnings as errors" ON)
option(RANLAB_SDK_SANITIZE "Build with ASan + UBSan" OFF)
option(RANLAB_SDK_TSAN "Build with ThreadSanitizer (exclusive with ASan)" OFF)
option(RANLAB_SDK_TESTS "Build the tests and the conformance driver" ON)

add_library(ranlab_sdk_warnings INTERFACE)
target_compile_options(ranlab_sdk_warnings INTERFACE
  -Wall -Wextra -Wpedantic -Wshadow -Wconversion -Wsign-conversion
  -Wnon-virtual-dtor -Wold-style-cast -Wcast-align -Wnull-dereference
  $<$<BOOL:${RANLAB_SDK_WERROR}>:-Werror>)

if(RANLAB_SDK_SANITIZE)
  add_compile_options(-fsanitize=address,undefined -fno-omit-frame-pointer)
  add_link_options(-fsanitize=address,undefined)
elseif(RANLAB_SDK_TSAN)
  add_compile_options(-fsanitize=thread -fno-omit-frame-pointer)
  add_link_options(-fsanitize=thread)
endif()

# nlohmann/json: the same pinned, signature-checked release as netd.
include(FetchContent)
FetchContent_Declare(nlohmann_json
  URL https://github.com/nlohmann/json/releases/download/v3.12.0/json.tar.xz
  URL_HASH SHA256=42f6e95cad6ec532fd372391373363b62a14af6d771056dbfc86160e6dfff7aa
  FIND_PACKAGE_ARGS 3.12 NAMES nlohmann_json)
FetchContent_MakeAvailable(nlohmann_json)

find_package(Threads REQUIRED)

# Shared, so a C program (or Rust, Go ...) links one .so with a C ABI. Symbols are
# hidden by default; only the ranlab_* functions marked in ranlab.h are exported.
add_library(ranlab SHARED src/node.cpp)
target_include_directories(ranlab PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>)
target_link_libraries(ranlab
  PUBLIC nlohmann_json::nlohmann_json Threads::Threads
  PRIVATE ranlab_sdk_warnings)
set_target_properties(ranlab PROPERTIES
  VERSION ${PROJECT_VERSION} SOVERSION 0
  CXX_VISIBILITY_PRESET hidden VISIBILITY_INLINES_HIDDEN ON)

if(RANLAB_SDK_TESTS)
  enable_testing()
  FetchContent_Declare(googletest
    URL https://github.com/google/googletest/releases/download/v1.17.0/googletest-1.17.0.tar.gz
    URL_HASH SHA256=65fab701d9829d38cb77c14acdc431d2108bfdbf8979e40eb8ae567edf10b27c
    FIND_PACKAGE_ARGS NAMES GTest)
  set(INSTALL_GTEST OFF CACHE BOOL "" FORCE)
  FetchContent_MakeAvailable(googletest)

  add_executable(sdk_tests tests/queue_test.cpp tests/abi_test.cpp)
  target_include_directories(sdk_tests PRIVATE src)
  target_link_libraries(sdk_tests PRIVATE ranlab GTest::gtest_main ranlab_sdk_warnings)
  include(GoogleTest)
  gtest_discover_tests(sdk_tests)

  # Driven by sdk/conformance (pytest), like sdk/python's driver.
  add_executable(conformance_driver tests/conformance_driver.cpp)
  target_link_libraries(conformance_driver PRIVATE ranlab ranlab_sdk_warnings)

  add_executable(dummy_du examples/dummy_du.cpp)
  target_link_libraries(dummy_du PRIVATE ranlab ranlab_sdk_warnings)
endif()

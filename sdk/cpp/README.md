# ranlab SDK for C and C++

- `include/ranlab/ranlab.h`: the **C ABI**. Opaque handles, JSON as strings, and only
  these 18 functions exported, so Rust, Go or C can bind to it.
- `include/ranlab/node.hpp`: the **C++17 API**, header-only on top of the C ABI:
  `ranlab::connect()`, `stage`, `StageSpan` (RAII), `metric`, `log`, `event`,
  `inspector`, `action`, and `Watched<T>`.
- `src/mpmc_queue.hpp`: the lock-free bounded queue behind the reporting calls.

```cpp
#include <ranlab/node.hpp>

int main() {
  auto node = ranlab::connect();                 // a no-op handle without ranlab
  node.stage("boot", ranlab::Status::Ok);
  node.inspector("prb_map", ranlab::Ui::Table, [&] { return ranlab::Json::array(); });
  ranlab::Watched<uint32_t> ru_state{node, "ru_state", 0};
  ru_state = 3;                                  // reported on change, rate-limited
}
```

Build: `make sdk-cpp` (Debug with ASan + UBSan), `make sdk-cpp-test` (unit tests and the
shared conformance suite), `make sdk-cpp-tsan` (ThreadSanitizer, clang).
`examples/dummy_du.cpp` is a small node written against it.

Rules: reporting calls never block and are safe from any thread. Inspector and action
callbacks run on the SDK's worker thread. Destroy a `Watched` before its `Node`.

# Phase 21c: the C++ SDK and the shared conformance suite

## What was built
- `sdk/cpp`:
  - a C ABI (`ranlab.h`, 18 exported functions);
  - the core in C++17 (`src/node.cpp`);
  - a lock-free bounded MPMC queue (`src/mpmc_queue.hpp`);
  - a header-only C++ API (`node.hpp`): `Node` (move-only, RAII), `StageSpan`,
    inspectors and actions taking lambdas, `Watched<T>`.
- `sdk/conformance`: **one suite for both SDKs**. Each SDK has a small driver
  program; the suite runs it against the real agent hub and checks what the hub
  saw. Scenarios:
  - reports and their order;
  - log level;
  - stage spans;
  - no-op;
  - never blocking under a mute peer;
  - drops reported after a reconnect;
  - inspectors and actions;
  - `Watched` rate limiting (C++ only).
- `examples/dummy_du.cpp`: a C++ node. **Gate:** it reports `boot → f1-setup →
  cell-up`, a Watched `active_cells`, serves the `scheduler` inspector, and exits
  cleanly on SIGTERM.
- Make:
  - `make sdk-cpp` (ASan + UBSan);
  - `make sdk-cpp-test` (unit tests, conformance, part of `make all`);
  - `make sdk-cpp-tsan` (ThreadSanitizer).

  CI runs them in the C++ job.

## Concepts
- **ABI vs API.** The API is source-level: what code compiles against. The ABI is
  binary-level: symbol names, calling convention, struct layouts. C++ has no stable
  ABI (name mangling, `std::string` layouts and exceptions differ between compilers
  and versions), so the stable contract is C:
  - opaque handles (`ranlab_node*`), so callers never see a struct layout that could
    change;
  - plain types, and JSON as strings;
  - callbacks as function pointer plus `void* user`.

  Symbols are hidden by default (`-fvisibility=hidden`), and only `RANLAB_API`
  functions are exported. `nm -D libranlab.so` lists exactly the 18.
- **Trampolines.** C can't call a `std::function`. The C++ API stores the lambda in
  a `std::list` (whose element addresses never move) and passes a static function
  plus a pointer to the lambda as `user`. The trampoline catches every exception:
  an exception crossing into C is undefined behaviour.
- **Who frees what.** A callback result is `malloc`ed by the node and `free`d by the
  SDK, so both sides use the same allocator. This is the usual C-ABI rule: document
  ownership for every pointer.
- **Lock-free MPMC queue (Vyukov).** Each cell carries a sequence number that says
  whose turn it is. A producer claims a position with a compare-and-swap; only the
  winner writes, then *publishes* with a release store. A consumer's acquire load
  sees the data.
  - *Drop-oldest* without locks: a producer that finds the queue full pops one item
    itself, which the design allows because it supports several consumers.
  - The counters sit on separate cache lines (`alignas(64)`) to avoid **false
    sharing**.
  - The stress tests check two things: with 4 producers × 50 000 items, nothing is
    lost and each producer's order is kept; and when dropping, received + dropped =
    produced, with no duplicates.
- **Why lock-free matters here.** Node code may report from a real-time thread. A
  mutex can make a high-priority thread wait for a low-priority one that holds it
  (*priority inversion*). Producers only touch atomics, plus `notify_one` when the
  sender sleeps. (They still allocate a string for the JSON; a strictly real-time
  path would pre-allocate.)
- **RAII.**
  - `Node` closes in its destructor and is move-only, so the handle is freed exactly
    once.
  - `StageSpan` reports `running` when created, and `ok` or `failed` when destroyed;
    `std::uncaught_exceptions()` tells it whether an exception is unwinding the
    scope.
  - `Watched<T>` unregisters in its destructor, so declare it *after* the `Node`
    (C++ destroys in reverse order).
- **`Watched<T>`.** Assigning is a lock-free atomic store plus a dirty flag. The
  sender reports at most once per interval, and the latest value wins. (Test: 100
  assignments in a burst produce ≤ 5 reports, the last one 100.)
- **Sanitizers.**
  - ASan finds use-after-free and overflows.
  - UBSan finds undefined arithmetic and casts.
  - TSan finds data races: two threads touching the same memory, at least one
    writing, with no happens-before between them.

  I checked that TSan *does* fire here: a deliberate race exits with code 66.
- **A conformance suite.** Two implementations of one protocol drift apart unless
  one test suite holds them to the same behaviour. Drivers keep each SDK's test code
  tiny, and the assertions live once, in Python.

## Problems hit
- **Both SDKs lost drop counts at exit, found by the conformance suite.** Drops
  travelled only on the 10 s heartbeat, so a node that flushed and exited took its
  losses with it, silently. Both SDKs failed the same way, which is what a shared
  suite should show. Now pending drops go out in the next batch, and `flush()`
  waits for them.
- **`Ui::Json` shadowed `ranlab::Json`** (`-Wshadow -Werror`). The enumerator is
  now `Ui::Raw` (the wire value is still `"json"`).
- **A lifetime bug, in my own test.** It moved a `Node` while a `Watched` still
  borrowed it, so the Watched would have outlived the handle. Fixed, and the rule is
  documented on `Watched`.
- **Bugs found reviewing my own code before compiling:**
  - a leaked `shared_ptr` in `ranlab_watch`;
  - a "connection dead" flag that could survive into the next session and end it
    at once;
  - `flush()` could see an empty queue while a batch was still being written. It
    now marks "in flight" *before* taking items out.
- **No GCC TSan runtime.** `libtsan` isn't installed and needs sudo, so the TSan
  build uses clang, which ships its runtime. CI does the same.
- **A vacuous assertion** (`... or True`) slipped into a test draft. I deleted it.

## Debugging
- `nm -D --defined-only build/sdk-cpp/libranlab.so`: which symbols are exported. A
  C++ name showing up there means visibility broke.
- A crash under ASan prints the stack of the bad access *and* of the allocation or
  free. Read the "freed by thread" part first.
- `make sdk-cpp-tsan`: run it after touching any threading code. TSan reports name
  both conflicting accesses, with stacks.
- The node does nothing: `node.enabled()` is false, so the socket path didn't exist
  at `connect()` (set `RANLAB_AGENT_SOCKET`, or check the `/run/ranlab` mount).
- An inspector error says "exception: …": the lambda threw; the message is
  `what()`.

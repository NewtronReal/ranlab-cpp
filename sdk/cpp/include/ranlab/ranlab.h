/* ranlab node SDK: the C ABI.
 *
 * This is the stable contract (README, Node SDK): plain C types, opaque handles,
 * JSON passed as UTF-8 strings. C++ (ranlab/node.hpp), Rust, Go or anything with
 * a C FFI can bind to it. Once tagged, functions are only ever added, never
 * changed: an old binary keeps working against a newer library.
 *
 * Rules every function follows:
 *  - Reporting calls (stage, metric, log, event, watch_set) never block and
 *    never fail for I/O reasons. Without a controller they return immediately.
 *  - JSON arguments may be NULL (meaning "none"). Invalid JSON is ignored, with
 *    one warning on stderr.
 *  - Strings passed in are copied; the caller keeps ownership.
 */
#ifndef RANLAB_H
#define RANLAB_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define RANLAB_ABI_VERSION 1

/* The library is built with hidden symbols; only what is marked here is exported,
 * which keeps the ABI exactly this list. */
#if defined(__GNUC__) || defined(__clang__)
#define RANLAB_API __attribute__((visibility("default")))
#else
#define RANLAB_API
#endif

typedef struct ranlab_node ranlab_node;
typedef struct ranlab_watched ranlab_watched;

typedef enum {
    RANLAB_PENDING = 0,
    RANLAB_RUNNING = 1,
    RANLAB_OK = 2,
    RANLAB_FAILED = 3
} ranlab_status;

typedef enum { RANLAB_DEBUG = 0, RANLAB_INFO = 1, RANLAB_WARN = 2, RANLAB_ERROR = 3 } ranlab_level;

/* Callbacks for inspectors and actions. They run on the SDK's worker thread.
 * Return a string allocated with malloc(); the SDK frees it with free().
 * Set *ok to 1 and return JSON on success, or set *ok to 0 and return an error
 * message. Returning NULL is an error. */
typedef char* (*ranlab_inspector_fn)(void* user, int* ok);
typedef char* (*ranlab_action_fn)(const char* args_json, void* user, int* ok);

/* Connects in the background and returns at once. socket_path NULL means
 * $RANLAB_AGENT_SOCKET or /run/ranlab/agent.sock. If that file doesn't exist,
 * the handle is a no-op. queue_size 0 means 1000. Never returns NULL (except
 * when out of memory). */
RANLAB_API ranlab_node* ranlab_connect(const char* socket_path, size_t queue_size);

/* Flushes (up to 2 s), disconnects, joins the threads and frees the handle. */
RANLAB_API void ranlab_close(ranlab_node* node);

RANLAB_API int ranlab_enabled(const ranlab_node* node);   /* 1 if a socket was found */
RANLAB_API int ranlab_connected(const ranlab_node* node); /* 1 while a session is up */
RANLAB_API int ranlab_wait_connected(ranlab_node* node, int timeout_ms);
RANLAB_API int ranlab_flush(ranlab_node* node, int timeout_ms); /* 1 if everything was sent */
RANLAB_API uint64_t ranlab_dropped(const ranlab_node* node);    /* dropped since connect */
RANLAB_API ranlab_level ranlab_log_level(const ranlab_node* node);

RANLAB_API void ranlab_stage(ranlab_node* node, const char* name, ranlab_status status,
                             const char* detail_json);
RANLAB_API void ranlab_metric(ranlab_node* node, const char* name, double value,
                              const char* labels_json);
RANLAB_API void ranlab_log(ranlab_node* node, ranlab_level level, const char* message,
                           const char* fields_json);
RANLAB_API void ranlab_event(ranlab_node* node, const char* name, const char* data_json);

/* ui: "table", "kv", "timeseries", "json" or "log" (NULL: "json").
 * Returns 0 on success, -1 if an argument is invalid. */
RANLAB_API int ranlab_inspector(ranlab_node* node, const char* name, const char* ui,
                                const char* description, const char* output_schema_json,
                                ranlab_inspector_fn fn, void* user);
RANLAB_API int ranlab_action(ranlab_node* node, const char* name, const char* ui,
                             const char* description, const char* input_schema_json,
                             ranlab_action_fn fn, void* user);

/* A number reported as a metric whenever it changes, at most once per
 * min_interval_ms (the latest value wins). Setting it is lock-free. */
RANLAB_API ranlab_watched* ranlab_watch(ranlab_node* node, const char* name, double initial,
                                        int min_interval_ms);
RANLAB_API void ranlab_watch_set(ranlab_watched* w, double value);
RANLAB_API void ranlab_watch_free(ranlab_watched* w);

RANLAB_API const char* ranlab_version(void);

#ifdef __cplusplus
}
#endif

#endif /* RANLAB_H */

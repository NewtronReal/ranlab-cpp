/*
 * ranlab-init: the first process in a lab node container.
 *
 *   ranlab-init [-v] [-t SECONDS] [-w IFACE]... -- COMMAND [ARG...]
 *
 * 1. Waits until every interface named with -w (or in RANLAB_WAIT_IFACES,
 *    separated by spaces or commas) exists and is UP. netd adds those
 *    interfaces from outside after the container has started, so without this
 *    step the node's program would start before its fronthaul port exists.
 * 2. Starts COMMAND as a child and stays alive as its supervisor:
 *    - forwards SIGTERM, SIGINT, SIGHUP, SIGQUIT, SIGUSR1, SIGUSR2, SIGWINCH to it
 *      (as PID 1, a process without handlers ignores SIGTERM, so `docker stop`
 *      would otherwise wait 10 s and then SIGKILL);
 *    - reaps every child that exits, including orphans reparented to it, so no
 *      zombies accumulate;
 *    - exits with COMMAND's status (128 + N if it was killed by signal N).
 *
 * Exit codes of its own: 2 usage, 124 interfaces not ready in time (like
 * timeout(1)), 126 COMMAND could not be run, 127 COMMAND not found.
 *
 * Written in plain C with libc only, and linked statically, so one binary runs
 * in any image: Alpine (musl), Debian (glibc), or a distroless one.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <net/if.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define MAX_IFACES 32
#define POLL_MS 50
#define DEFAULT_TIMEOUT_S 60

enum { EXIT_USAGE = 2, EXIT_TIMEOUT = 124, EXIT_CANNOT_RUN = 126, EXIT_NOT_FOUND = 127 };

static int verbose;

static void say(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fputs("ranlab-init: ", stderr);
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
}

static void usage(void) {
    fputs("usage: ranlab-init [-v] [-t SECONDS] [-w IFACE]... -- COMMAND [ARG...]\n"
          "  -w IFACE    wait until IFACE exists and is up (repeatable;\n"
          "              also read from RANLAB_WAIT_IFACES)\n"
          "  -t SECONDS  give up waiting after SECONDS (default 60, 0 = forever;\n"
          "              also read from RANLAB_WAIT_TIMEOUT)\n"
          "  -v          log what happens\n",
          stderr);
}

struct config {
    const char *ifaces[MAX_IFACES];
    int n_ifaces;
    long timeout_s;
    char **argv;  /* COMMAND [ARG...], NULL-terminated */
};

static int add_iface(struct config *c, const char *name) {
    if (name[0] == '\0') return 0;
    if (strlen(name) >= IFNAMSIZ) {
        say("interface name too long: %s", name);
        return -1;
    }
    if (c->n_ifaces == MAX_IFACES) {
        say("too many interfaces (max %d)", MAX_IFACES);
        return -1;
    }
    c->ifaces[c->n_ifaces++] = name;
    return 0;
}

static int parse_timeout(const char *s, long *out) {
    char *end;
    errno = 0;
    long v = strtol(s, &end, 10);
    if (errno != 0 || end == s || *end != '\0' || v < 0 || v > 86400) {
        say("invalid timeout: %s", s);
        return -1;
    }
    *out = v;
    return 0;
}

static int parse_args(int argc, char **argv, struct config *c) {
    c->n_ifaces = 0;
    c->timeout_s = DEFAULT_TIMEOUT_S;
    c->argv = NULL;

    const char *env_timeout = getenv("RANLAB_WAIT_TIMEOUT");
    if (env_timeout && parse_timeout(env_timeout, &c->timeout_s) != 0) return -1;
    /* strtok modifies its input, so split a private copy. Never freed: it lives
     * as long as the process, and c->ifaces points into it. */
    const char *env_ifaces = getenv("RANLAB_WAIT_IFACES");
    if (env_ifaces) {
        char *copy = strdup(env_ifaces);
        if (!copy) return -1;
        for (char *tok = strtok(copy, " ,"); tok; tok = strtok(NULL, " ,")) {
            if (add_iface(c, tok) != 0) return -1;
        }
    }

    int i = 1;
    for (; i < argc; i++) {
        const char *a = argv[i];
        if (strcmp(a, "--") == 0) {
            i++;
            break;
        }
        if (strcmp(a, "-v") == 0) {
            verbose = 1;
        } else if (strcmp(a, "-w") == 0 && i + 1 < argc) {
            if (add_iface(c, argv[++i]) != 0) return -1;
        } else if (strcmp(a, "-t") == 0 && i + 1 < argc) {
            if (parse_timeout(argv[++i], &c->timeout_s) != 0) return -1;
        } else if (strcmp(a, "-h") == 0 || strcmp(a, "--help") == 0) {
            usage();
            exit(0);
        } else {
            say("unexpected argument: %s", a);
            return -1;
        }
    }
    if (i >= argc) {
        say("no command given");
        return -1;
    }
    c->argv = &argv[i];
    return 0;
}

/* 1 if the interface exists and is administratively up, else 0. */
static int iface_ready(int sock, const char *name) {
    struct ifreq ifr;
    memset(&ifr, 0, sizeof ifr);
    strncpy(ifr.ifr_name, name, IFNAMSIZ - 1);
    if (ioctl(sock, SIOCGIFFLAGS, &ifr) != 0) return 0; /* ENODEV: not there yet */
    return (ifr.ifr_flags & IFF_UP) != 0;
}

static long elapsed_ms(const struct timespec *start) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (now.tv_sec - start->tv_sec) * 1000L + (now.tv_nsec - start->tv_nsec) / 1000000L;
}

/* Signals that stop the wait, or that are forwarded to the child later. */
static const int forwarded[] = {SIGTERM, SIGINT, SIGHUP, SIGQUIT, SIGUSR1, SIGUSR2, SIGWINCH};

static int is_forwarded(int sig) {
    for (size_t i = 0; i < sizeof forwarded / sizeof forwarded[0]; i++) {
        if (forwarded[i] == sig) return 1;
    }
    return 0;
}

/*
 * Waits for the interfaces. The pause between checks is a sigtimedwait() on the
 * blocked signals, so a SIGTERM during the wait ends it at once instead of being
 * lost. Returns 0 when ready, or the exit code to use.
 */
static int wait_for_ifaces(const struct config *c, const sigset_t *signals) {
    if (c->n_ifaces == 0) return 0;
    int sock = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0); /* any socket works for ioctl */
    if (sock < 0) {
        say("socket: %s", strerror(errno));
        return EXIT_CANNOT_RUN;
    }
    struct timespec start;
    clock_gettime(CLOCK_MONOTONIC, &start);
    int announced = 0;
    for (;;) {
        int missing = -1;
        for (int i = 0; i < c->n_ifaces; i++) {
            if (!iface_ready(sock, c->ifaces[i])) {
                missing = i;
                break;
            }
        }
        if (missing < 0) {
            /* Always logged: `docker logs` then shows when the node's ports arrived. */
            say("interfaces ready after %ld ms", elapsed_ms(&start));
            close(sock);
            return 0;
        }
        if (!announced) {
            say("waiting for interface %s", c->ifaces[missing]);
            announced = 1;
        }
        if (c->timeout_s > 0 && elapsed_ms(&start) >= c->timeout_s * 1000L) {
            say("gave up after %ld s: interface %s is missing or down", c->timeout_s,
                c->ifaces[missing]);
            close(sock);
            return EXIT_TIMEOUT;
        }
        struct timespec pause = {0, POLL_MS * 1000000L};
        siginfo_t info;
        int sig = sigtimedwait(signals, &info, &pause);
        if (sig > 0 && is_forwarded(sig)) {
            say("got signal %d while waiting; exiting", sig);
            close(sock);
            return 128 + sig;
        }
    }
}

static int status_to_code(int status) {
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 1;
}

int main(int argc, char **argv) {
    struct config cfg;
    if (parse_args(argc, argv, &cfg) != 0) {
        usage();
        return EXIT_USAGE;
    }

    /*
     * Block every signal we care about and collect them with sigtimedwait()
     * instead of using handlers: no async-signal-safety concerns, and no signal
     * can arrive between "check" and "sleep". Faults (SIGSEGV...) stay unblocked.
     */
    sigset_t all, original;
    sigemptyset(&all);
    for (size_t i = 0; i < sizeof forwarded / sizeof forwarded[0]; i++) sigaddset(&all, forwarded[i]);
    sigaddset(&all, SIGCHLD);
    sigprocmask(SIG_BLOCK, &all, &original);

    /* Not PID 1 (e.g. run by hand): become a subreaper, so orphans of the command
     * are reparented to us rather than to the real init, and we can reap them. */
    if (getpid() != 1) prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0);

    int rc = wait_for_ifaces(&cfg, &all);
    if (rc != 0) return rc;

    pid_t child = fork();
    if (child < 0) {
        say("fork: %s", strerror(errno));
        return EXIT_CANNOT_RUN;
    }
    if (child == 0) {
        sigprocmask(SIG_SETMASK, &original, NULL); /* the command gets normal signals */
        execvp(cfg.argv[0], cfg.argv);
        say("cannot run %s: %s", cfg.argv[0], strerror(errno));
        _exit(errno == ENOENT ? EXIT_NOT_FOUND : EXIT_CANNOT_RUN);
    }
    if (verbose) say("started %s as pid %d", cfg.argv[0], (int)child);

    for (;;) {
        siginfo_t info;
        int sig = sigwaitinfo(&all, &info);
        if (sig < 0) continue; /* EINTR */
        if (sig != SIGCHLD) {
            if (verbose) say("forwarding signal %d to pid %d", sig, (int)child);
            kill(child, sig);
            continue;
        }
        /* SIGCHLD: several children may have exited, but signals don't queue, so
         * reap until there is nothing left to reap. */
        for (;;) {
            int status;
            pid_t pid = waitpid(-1, &status, WNOHANG);
            if (pid <= 0) break;
            if (pid == child) {
                int code = status_to_code(status);
                if (verbose) say("%s exited with %d", cfg.argv[0], code);
                return code;
            }
            if (verbose) say("reaped orphan pid %d", (int)pid);
        }
    }
}

"""The Python side of the shared SDK conformance suite. Each scenario does exactly
what sdk/cpp/tests/conformance_driver.cpp does. Usage: driver_python.py SCENARIO SOCKET"""

from __future__ import annotations

import os
import sys
import time

import ranlab


def say(line: str) -> None:
    print(line, flush=True)


def main() -> int:
    scenario, path = sys.argv[1], sys.argv[2]
    if scenario == "noop":
        node = ranlab.connect(path)
        t = time.perf_counter()
        for i in range(10000):
            node.stage("boot")
            node.metric("x", i)
            node.log.error("nobody listens")
        say(f"enabled {int(node.enabled)} elapsed_ms {int((time.perf_counter() - t) * 1000)}")
        return 0
    if scenario == "mute":
        node = ranlab.connect(path, queue_size=10)
        t = time.perf_counter()
        for i in range(10000):
            node.metric("x", i)
        elapsed = int((time.perf_counter() - t) * 1000)
        flushed = node.flush(timeout=0.2)
        say(f"elapsed_ms {elapsed} dropped {node.dropped} flushed {int(flushed)}")
        os._exit(0)  # the mute peer never answers: don't wait in close()

    node = ranlab.connect(path, queue_size=10 if scenario == "drops" else 1000)
    if not node.wait_connected(5):
        say("not connected")
        return 1
    if scenario == "reports":
        node.stage("boot", "ok")
        node.metric("ptp_offset_ns", 42.5, labels={"port": "fh0"})
        node.log.warn("PRACH late", slot=3)
        node.event("carrier", {"cc": 0})
    elif scenario == "loglevel":
        node.log.info("filtered")
        node.log.warn("kept")
        node.log.error("kept too")
    elif scenario == "span":
        with node.stage_span("netconf-up"):
            pass
        try:
            with node.stage_span("ptp-locked"):
                raise RuntimeError("boom")
        except RuntimeError:
            pass
    elif scenario == "drops":
        say("connected")
        sys.stdin.readline()  # the hub goes away now
        for i in range(50):
            node.metric("m", i)
        say(f"sent {node.dropped}")
        sys.stdin.readline()  # the hub is back
    elif scenario == "invoke":
        node.inspector("state", ui="kv")(lambda: {"n": 7})
        node.action(
            "add",
            input_schema={
                "type": "object",
                "properties": {"x": {"type": "integer"}},
                "required": ["x"],
            },
        )(lambda args: {"sum": args["x"] + 1})

        def broken():
            raise RuntimeError("boom")

        node.inspector("broken")(broken)
        say("ready")
        sys.stdin.readline()
    else:
        say(f"unknown scenario {scenario}")
        return 2
    node.flush(10)
    say("done")
    node.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

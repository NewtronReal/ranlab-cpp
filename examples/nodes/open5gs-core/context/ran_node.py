#!/usr/bin/env python3
"""Runs an unmodified 5G program (OCUDU gNB, Open5GS, srsUE) as a ranlab node.

The program knows nothing about ranlab. This wrapper does the ranlab side:

1. puts the lab addresses on the node's interfaces (RAN_ADDR_<iface>=cidr,...),
2. renders the program's config from a template with the node's env,
3. runs the setup commands (the core starts MongoDB and adds its subscriber),
4. starts the program, sends every output line to the node's log, and turns
   the lines that matter into stages (role.json maps a regex to each stage).

Every package carries the same copy of this file and its own role.json
(controller/tests/test_ran_examples.py checks the copies match).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import string
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import ranlab

ROLE = Path(os.environ.get("RAN_ROLE", "/opt/ran/role.json"))
ADDR_PREFIX = "RAN_ADDR_"
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")  # Open5GS colours its output even without a tty
LEVELS = (  # first match wins; the programs' own words for their levels
    (re.compile(r"\b(error|fatal|failed|failure)\b", re.I), "error"),
    (re.compile(r"\b(warn|warning)\b", re.I), "warn"),
)


@dataclass
class Rule:
    stage: str
    pattern: re.Pattern[str]
    status: str = "ok"


@dataclass
class Role:
    name: str
    command: list[str]
    stages: list[Rule]
    failures: list[Rule] = field(default_factory=list)
    defaults: dict[str, str] = field(default_factory=dict)
    templates: list[tuple[str, str]] = field(default_factory=list)
    setup: list[list[str]] = field(default_factory=list)


def load_role(raw: dict[str, Any]) -> Role:
    def rules(items: list[dict[str, str]], status: str) -> list[Rule]:
        return [Rule(r["stage"], re.compile(r["pattern"]), status) for r in items]

    return Role(
        name=raw["name"],
        command=list(raw["command"]),
        stages=rules(raw["stages"], "ok"),
        failures=rules(raw.get("failures", []), "failed"),
        defaults=dict(raw.get("defaults", {})),
        templates=[(t["src"], t["dst"]) for t in raw.get("templates", [])],
        setup=[list(c) for c in raw.get("setup", [])],
    )


def settings(role: Role, env: dict[str, str]) -> dict[str, str]:
    """The template variables: the role's defaults, overridden by the node's env."""
    return {**role.defaults, **{k: v for k, v in env.items() if k in role.defaults}}


def render(text: str, values: dict[str, str]) -> str:
    """$NAME / ${NAME} substitution. A missing name is an error, not a blank."""
    return string.Template(text).substitute(values)


def addresses(env: dict[str, str]) -> dict[str, list[str]]:
    """RAN_ADDR_n2=10.53.1.1/24 -> {"n2": ["10.53.1.1/24"]}. Sorted, for a stable order."""
    out: dict[str, list[str]] = {}
    for key in sorted(env):
        if key.startswith(ADDR_PREFIX) and env[key].strip():
            out[key[len(ADDR_PREFIX) :]] = [a.strip() for a in env[key].split(",") if a.strip()]
    return out


def level(line: str) -> str:
    for pattern, name in LEVELS:
        if pattern.search(line):
            return name
    return "info"


class Tracker:
    """Turns output lines into stage changes. Stages start pending; the first is
    'running' when the program starts, and each match moves on to the next."""

    def __init__(self, role: Role) -> None:
        self._role = role
        self.done: dict[str, dict[str, str]] = {}
        self.failed: dict[str, dict[str, str]] = {}

    def first(self) -> str | None:
        return self._role.stages[0].stage if self._role.stages else None

    def feed(self, line: str) -> list[tuple[str, str, dict[str, str]]]:
        """The (stage, status, detail) changes this line causes, in order."""
        changes: list[tuple[str, str, dict[str, str]]] = []
        for rule in self._role.failures:
            m = rule.pattern.search(line)
            if m:
                groups = {k: v for k, v in m.groupdict().items() if v is not None}
                detail = {"line": line.strip()[:200], **groups}
                self.failed[rule.stage] = detail
                self.done.pop(rule.stage, None)
                changes.append((rule.stage, "failed", detail))
        stages = self._role.stages
        for i, rule in enumerate(stages):
            if rule.stage in self.done:
                continue
            m = rule.pattern.search(line)
            if not m:
                continue
            detail = {k: v for k, v in m.groupdict().items() if v is not None}
            self.done[rule.stage] = detail
            self.failed.pop(rule.stage, None)
            changes.append((rule.stage, "ok", detail))
            nxt = stages[i + 1].stage if i + 1 < len(stages) else None
            if nxt is not None and nxt not in self.done:
                changes.append((nxt, "running", {}))
        return changes


def line_buffered(argv: list[str]) -> list[str]:
    """C and C++ programs buffer stdout in 4 KiB blocks when it is a pipe, so their
    lines would reach the log late, in bursts. stdbuf makes them flush per line."""
    return ["stdbuf", "-oL", "-eL", *argv] if shutil.which("stdbuf") else argv


def ip(*args: str) -> None:
    subprocess.run(["ip", *args], check=True, capture_output=True, text=True)


def configure(node: Any, addrs: dict[str, list[str]]) -> None:
    for iface, cidrs in addrs.items():
        for cidr in cidrs:
            ip("addr", "replace", cidr, "dev", iface)
        ip("link", "set", iface, "up")
        node.log.info("addresses set", iface=iface, addresses=", ".join(cidrs))


def pump(
    stream: Any, node: Any, source: str, tracker: Tracker | None, lock: threading.Lock
) -> None:
    for raw in iter(stream.readline, ""):
        line = ANSI.sub("", raw).rstrip()
        if not line:
            continue
        print(f"[{source}] {line}", flush=True)  # docker logs keeps the raw output too
        getattr(node.log, level(line))(line, source=source)
        if tracker is None:
            continue
        with lock:
            changes = tracker.feed(line)
        for stage, status, detail in changes:
            node.stage(stage, status, detail or None)


def run_setup(node: Any, argv: list[str]) -> None:
    node.log.info("setup", command=" ".join(argv))
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert proc.stdout is not None
    pump(proc.stdout, node, "setup", None, threading.Lock())
    if proc.wait() != 0:
        raise RuntimeError(f"setup {' '.join(argv)} exited with {proc.returncode}")


def main() -> int:
    role = load_role(json.loads(ROLE.read_text()))
    env = dict(os.environ)
    values = settings(role, env)
    node = ranlab.connect()
    tracker = Tracker(role)
    state: dict[str, Any] = {"pid": None, "exit": None}
    addrs = addresses(env)

    @node.inspector("ran", ui="kv", description=f"{role.name}: settings and process")
    def ran_state() -> dict:
        return {
            "role": role.name,
            **{f"addr.{k}": ", ".join(v) for k, v in addrs.items()},
            **values,
            "pid": state["pid"],
            "exit": state["exit"],
            "stages done": ", ".join(tracker.done) or "none",
        }

    @node.action(
        "ping",
        ui="table",
        description="Ping an address from this node (the UE pings through its 5G tunnel)",
        input_schema={
            "type": "object",
            "properties": {
                "target": {"type": "string", "pattern": "^[0-9a-fA-F.:]+$"},
                "count": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3},
            },
            "required": ["target"],
            "additionalProperties": False,
        },
    )
    def ping(args: dict) -> list:
        cmd = ["ping", "-n", "-c", str(args.get("count", 3)), "-W", "2", args["target"]]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
        lines = (out.stdout + out.stderr).strip().splitlines()
        return [{"line": line} for line in lines] + [{"line": f"exit {out.returncode}"}]

    node.stage("boot")
    try:
        configure(node, addrs)
        for src, dst in role.templates:
            Path(dst).parent.mkdir(parents=True, exist_ok=True)
            Path(dst).write_text(render(Path(src).read_text(), values))
        for argv in role.setup:
            run_setup(node, [render(a, values) for a in argv])
    except (KeyError, OSError, RuntimeError, subprocess.CalledProcessError) as e:
        why = getattr(e, "stderr", None) or str(e)
        node.log.error("start failed", reason=str(why).strip())
        node.stage("boot", "failed", {"reason": str(why).strip()[:200]})
        node.close()
        return 1

    first = tracker.first()
    if first is not None:
        node.stage(first, "running")
    # stdin is a pipe that stays open: the gNB reads console commands from it.
    proc = subprocess.Popen(
        line_buffered([render(a, values) for a in role.command]),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    state["pid"] = proc.pid
    node.log.info("started", command=" ".join(role.command), pid=proc.pid)
    signal.signal(signal.SIGTERM, lambda *_: proc.terminate())
    assert proc.stdout is not None
    pump(proc.stdout, node, role.name, tracker, threading.Lock())
    code = proc.wait()
    state["exit"] = code
    if code:
        node.log.error("exited", code=code)
    else:
        node.log.info("exited", code=code)
    pending = [r.stage for r in role.stages if r.stage not in tracker.done]
    if pending:
        node.stage(pending[0], "failed", {"reason": f"{role.name} exited with {code}"})
    node.close()
    return code


if __name__ == "__main__":
    sys.exit(main())

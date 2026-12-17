"""Checks for node -> hub messages. proto/agent.schema.json is the full contract
(the tests hold the hub to it); these are the checks the hub needs at runtime,
without loading the schema from disk."""

from __future__ import annotations

import re
from typing import Any

PROTOCOL = 1
NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
STAGE_STATUS = {"pending", "running", "ok", "failed"}
LEVELS = {"debug", "info", "warn", "error"}
UI = {"table", "kv", "timeseries", "json", "log"}


def _num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _obj(msg: dict[str, Any], key: str) -> bool:
    return key not in msg or isinstance(msg[key], dict)


def _registrations(v: Any) -> bool:
    return isinstance(v, list) and all(
        isinstance(r, dict)
        and isinstance(r.get("name"), str)
        and NAME.match(r["name"])
        and r.get("ui", "json") in UI
        for r in v
    )


def problem(msg: dict[str, Any]) -> str | None:
    """None if a node -> hub message is acceptable, else why not."""
    t = msg.get("type")
    match t:
        case "hello":
            if not isinstance(msg.get("protocol"), int) or not isinstance(msg.get("sdk"), str):
                return "hello needs integer 'protocol' and string 'sdk'"
        case "stage":
            if not isinstance(msg.get("name"), str) or not NAME.match(msg["name"]):
                return "stage needs a 'name' of 1-64 characters [A-Za-z0-9_.:-]"
            if msg.get("status") not in STAGE_STATUS:
                return f"stage 'status' must be one of {sorted(STAGE_STATUS)}"
            if not _obj(msg, "detail"):
                return "stage 'detail' must be an object"
        case "metric":
            if not isinstance(msg.get("name"), str) or not NAME.match(msg["name"]):
                return "metric needs a 'name' of 1-64 characters [A-Za-z0-9_.:-]"
            if not _num(msg.get("value")):
                return "metric 'value' must be a number"
            labels = msg.get("labels", {})
            if not isinstance(labels, dict) or not all(isinstance(x, str) for x in labels.values()):
                return "metric 'labels' must map strings to strings"
        case "log":
            if msg.get("level") not in LEVELS:
                return f"log 'level' must be one of {sorted(LEVELS)}"
            if not isinstance(msg.get("message"), str):
                return "log needs a string 'message'"
            if not _obj(msg, "fields"):
                return "log 'fields' must be an object"
        case "event":
            if not isinstance(msg.get("name"), str) or not NAME.match(msg["name"]):
                return "event needs a 'name' of 1-64 characters [A-Za-z0-9_.:-]"
            if not _obj(msg, "data"):
                return "event 'data' must be an object"
        case "register":
            for key in ("inspectors", "actions"):
                if key in msg and not _registrations(msg[key]):
                    return f"register '{key}' must be a list of {{name, ui?, ...}}"
        case "result":
            if not isinstance(msg.get("id"), int) or not isinstance(msg.get("ok"), bool):
                return "result needs integer 'id' and boolean 'ok'"
        case "ack":
            if not isinstance(msg.get("seq"), int) or msg["seq"] < 0:
                return "ack needs a non-negative integer 'seq'"
        case "heartbeat":
            d = msg.get("drops", 0)
            if not isinstance(d, int) or d < 0:
                return "heartbeat 'drops' must be a non-negative integer"
        case _:
            return f"unknown message type {t!r}"
    return None

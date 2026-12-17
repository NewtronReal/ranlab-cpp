"""Length-prefixed JSON frames over asyncio streams (proto/agent.md, Framing)."""

from __future__ import annotations

import asyncio
import json
import struct
from typing import Any

MAX_PAYLOAD = 1 << 20


class FrameError(Exception):
    """The byte stream is broken: the next frame boundary can't be found any more."""


def encode(msg: dict[str, Any]) -> bytes:
    payload = json.dumps(msg, separators=(",", ":")).encode()
    if len(payload) > MAX_PAYLOAD:
        raise FrameError(f"frame of {len(payload)} bytes exceeds {MAX_PAYLOAD}")
    return struct.pack(">I", len(payload)) + payload


async def read_frame(reader: asyncio.StreamReader) -> dict[str, Any] | None:
    """The next message, or None at a clean end of stream (EOF between frames)."""
    try:
        head = await reader.readexactly(4)
    except asyncio.IncompleteReadError as e:
        if not e.partial:
            return None
        raise FrameError("connection closed inside a frame header") from e
    (n,) = struct.unpack(">I", head)
    if n > MAX_PAYLOAD:
        raise FrameError(f"frame length {n} exceeds {MAX_PAYLOAD}")
    try:
        payload = await reader.readexactly(n)
    except asyncio.IncompleteReadError as e:
        raise FrameError(f"connection closed after {len(e.partial)} of {n} payload bytes") from e
    try:
        msg = json.loads(payload)
    except ValueError as e:
        raise FrameError(f"payload is not JSON: {e}") from e
    if not isinstance(msg, dict):
        raise FrameError("payload is not a JSON object")
    return msg

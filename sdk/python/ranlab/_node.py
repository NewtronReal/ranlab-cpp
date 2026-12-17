"""The SDK's moving parts.

Two rules shape everything here:

* **Never block the caller.** A node's hot loop (or a real-time thread) calls
  ``stage``/``metric``/``log``; those only append to a bounded in-memory queue
  and return. A background *sender* thread owns the socket and does the I/O.
  If the hub is slow or gone, the queue fills; then the *oldest* message is
  dropped (newer data is more useful) and counted, and the count travels with
  the next heartbeat so the loss is visible, not silent.
* **No controller, no cost.** Without the socket, ``connect()`` returns a
  handle whose methods return immediately. The same binary runs in production.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import socket
import struct
import sys
import threading
import time
from collections import deque
from collections.abc import Iterator
from typing import Any, Callable

PROTOCOL = 1
DEFAULT_SOCKET = "/run/ranlab/agent.sock"
MAX_PAYLOAD = 1 << 20
STATUSES = ("pending", "running", "ok", "failed")
LEVELS = ("debug", "info", "warn", "error")
_RANK = {lvl: i for i, lvl in enumerate(LEVELS)}

Message = dict[str, Any]


def _encode(msg: Message) -> bytes:
    payload = json.dumps(msg, separators=(",", ":"), default=str).encode()
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"message of {len(payload)} bytes exceeds {MAX_PAYLOAD}")
    return struct.pack(">I", len(payload)) + payload


def _recv_exact(sock: socket.socket, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def _read_frame(sock: socket.socket) -> Message | None:
    head = _recv_exact(sock, 4)
    if head is None:
        return None
    (n,) = struct.unpack(">I", head)
    if n > MAX_PAYLOAD:
        raise ConnectionError(f"frame length {n} exceeds {MAX_PAYLOAD}")
    payload = _recv_exact(sock, n)
    if payload is None:
        return None
    msg = json.loads(payload)
    if not isinstance(msg, dict):
        raise ConnectionError("frame is not a JSON object")
    return msg


class _Log:
    """``node.log.info("msg", key=value)``. Lines below the level the controller
    asked for (hello_reply ``logLevel``) are dropped before they are queued."""

    def __init__(self, node: Node) -> None:
        self._node = node

    def __call__(self, level: str, message: str, **fields: Any) -> None:
        if level not in _RANK:
            raise ValueError(f"log level must be one of {LEVELS}")
        if _RANK[level] < _RANK[self._node.log_level]:
            return
        self._node._put({"type": "log", "level": level, "message": str(message), "fields": fields})

    def debug(self, message: str, **fields: Any) -> None:
        self("debug", message, **fields)

    def info(self, message: str, **fields: Any) -> None:
        self("info", message, **fields)

    def warn(self, message: str, **fields: Any) -> None:
        self("warn", message, **fields)

    def error(self, message: str, **fields: Any) -> None:
        self("error", message, **fields)


class Node:
    """A connection to the controller. Create it with :func:`connect`."""

    def __init__(
        self,
        path: str | None,
        *,
        queue_size: int = 1000,
        heartbeat: float = 10.0,
        sdk_name: str = "python",
    ) -> None:
        self.path = path
        self.enabled = path is not None
        self.lab: str | None = None
        self.name: str | None = None
        self.log_level = "info"
        self.log = _Log(self)
        self._queue: deque[Message] = deque()
        self._queue_size = max(1, queue_size)
        self._cond = threading.Condition()
        self._drops = 0  # since the last heartbeat
        self._dropped_total = 0
        self._heartbeat = heartbeat
        self._sdk = sdk_name
        self._connected = threading.Event()
        self._closing = False
        self._sock: socket.socket | None = None
        self._inflight = 0  # taken from the queue, not yet written
        self._handlers: dict[str, Callable[[Message], None]] = {}
        self._sender: threading.Thread | None = None
        if self.enabled:
            self._sender = threading.Thread(target=self._run, name="ranlab-sdk", daemon=True)
            self._sender.start()

    # --- public API: never blocks, never raises for I/O reasons -----------------

    def stage(self, name: str, status: str = "ok", detail: dict[str, Any] | None = None) -> None:
        if status not in STATUSES:
            raise ValueError(f"stage status must be one of {STATUSES}")
        msg: Message = {"type": "stage", "name": name, "status": status}
        if detail:
            msg["detail"] = detail
        self._put(msg)

    @contextlib.contextmanager
    def stage_span(self, name: str) -> Iterator[None]:
        """``running`` on entry, ``ok`` on exit, ``failed`` (with the error) if the
        block raises. The exception is not swallowed."""
        self.stage(name, "running")
        try:
            yield
        except BaseException as e:
            self.stage(name, "failed", {"error": f"{type(e).__name__}: {e}"})
            raise
        self.stage(name, "ok")

    def metric(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        msg: Message = {"type": "metric", "name": name, "value": value}
        if labels:
            msg["labels"] = {str(k): str(v) for k, v in labels.items()}
        self._put(msg)

    def event(self, name: str, data: dict[str, Any] | None = None) -> None:
        msg: Message = {"type": "event", "name": name}
        if data:
            msg["data"] = data
        self._put(msg)

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    @property
    def dropped(self) -> int:
        """Messages dropped because the queue was full, since connect()."""
        return self._dropped_total

    def wait_connected(self, timeout: float | None = None) -> bool:
        return self.enabled and self._connected.wait(timeout)

    def flush(self, timeout: float = 5.0) -> bool:
        """Waits until everything queued so far is written. False on timeout."""
        if not self.enabled:
            return True
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._queue or self._inflight:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(left)
        return True

    def close(self, timeout: float = 2.0) -> None:
        if not self.enabled or self._closing:
            return
        self.flush(timeout)
        with self._cond:
            self._closing = True
            self._cond.notify_all()
        sock = self._sock
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        if self._sender is not None:
            self._sender.join(timeout)

    def __enter__(self) -> Node:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- internals ----------------------------------------------------------------

    def _put(self, msg: Message) -> None:
        if not self.enabled or self._closing:
            return
        with self._cond:
            if len(self._queue) >= self._queue_size:
                self._queue.popleft()  # drop the oldest
                self._drops += 1
                self._dropped_total += 1
            self._queue.append(msg)
            self._cond.notify()

    def _run(self) -> None:
        """The sender thread: connect (with backoff), then write queued messages."""
        backoff = 0.05
        warned = False
        while not self._closing:
            try:
                sock = self._open()
            except OSError as e:
                if e.errno in (errno.EACCES, errno.EPERM) and not warned:
                    print(f"ranlab: cannot connect to {self.path}: {e}; retrying", file=sys.stderr)
                    warned = True
                self._sleep(backoff)
                backoff = min(backoff * 2, 5.0)
                continue
            backoff = 0.05
            try:
                self._pump(sock)
            except (OSError, ConnectionError, ValueError):
                pass
            finally:
                self._connected.clear()
                self._sock = None
                with contextlib.suppress(OSError):
                    sock.close()
                with self._cond:
                    self._inflight = 0
                    self._cond.notify_all()

    def _sleep(self, seconds: float) -> None:
        with self._cond:
            if not self._closing:
                self._cond.wait(seconds)

    def _open(self) -> socket.socket:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(5)
            sock.connect(self.path or DEFAULT_SOCKET)
            sock.sendall(
                _encode(
                    {
                        "type": "hello",
                        "protocol": PROTOCOL,
                        "sdk": self._sdk,
                        "version": _version(),
                        "pid": os.getpid(),
                    }
                )
            )
            reply = _read_frame(sock)
            if reply is None or reply.get("type") != "hello_reply":
                raise ConnectionError(f"expected hello_reply, got {reply!r}")
            sock.settimeout(None)
        except BaseException:
            sock.close()
            raise
        self.lab, self.name = reply.get("lab"), reply.get("node")
        level = reply.get("logLevel")
        if level in _RANK:
            self.log_level = level
        self._sock = sock
        self._connected.set()
        return sock

    def _pump(self, sock: socket.socket) -> None:
        reader = threading.Thread(
            target=self._read_loop, args=(sock,), name="ranlab-sdk-reader", daemon=True
        )
        reader.start()
        next_beat = time.monotonic() + self._heartbeat
        while True:
            with self._cond:
                while not self._queue and not self._closing and self._sock is sock:
                    left = next_beat - time.monotonic()
                    if left <= 0:
                        break
                    self._cond.wait(left)
                if self._closing and not self._queue:
                    return
                if self._sock is not sock:  # the reader saw the connection end
                    return
                batch = list(self._queue)
                self._queue.clear()
                self._inflight = len(batch)
                drops, beat = 0, time.monotonic() >= next_beat
                if beat:
                    drops, self._drops = self._drops, 0
            if beat:
                batch.append({"type": "heartbeat", "drops": drops})
                next_beat = time.monotonic() + self._heartbeat
            try:
                sock.sendall(b"".join(_encode(m) for m in batch))
            except BaseException:
                with self._cond:  # put them back, in order, ahead of newer ones
                    self._queue.extendleft(reversed([m for m in batch if m["type"] != "heartbeat"]))
                    while len(self._queue) > self._queue_size:
                        self._queue.popleft()
                        self._drops += 1
                        self._dropped_total += 1
                    if beat:
                        self._drops += drops
                raise
            with self._cond:
                self._inflight = 0
                self._cond.notify_all()

    def _read_loop(self, sock: socket.socket) -> None:
        try:
            while (msg := _read_frame(sock)) is not None:
                handler = self._handlers.get(str(msg.get("type")))
                if handler is not None:
                    handler(msg)
                elif msg.get("type") == "error":
                    print(
                        f"ranlab: hub error {msg.get('code')}: {msg.get('message')}",
                        file=sys.stderr,
                    )
        except (OSError, ValueError, ConnectionError):
            pass
        finally:
            with self._cond:
                if self._sock is sock:
                    self._sock = None  # tells the sender to reconnect
                self._cond.notify_all()
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)


def _version() -> str:
    from . import __version__

    return __version__


def connect(path: str | None = None, *, queue_size: int = 1000, heartbeat: float = 10.0) -> Node:
    """Connects to the controller in the background and returns at once.

    ``path``: the agent socket (default ``$RANLAB_AGENT_SOCKET`` or
    ``/run/ranlab/agent.sock``). If it doesn't exist, the handle is a no-op.
    """
    p = path or os.environ.get("RANLAB_AGENT_SOCKET") or DEFAULT_SOCKET
    return Node(p if os.path.exists(p) else None, queue_size=queue_size, heartbeat=heartbeat)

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


UI_HINTS = ("table", "kv", "timeseries", "json", "log")


class Event:
    """An event routed to this node (the controller's event envelope)."""

    __slots__ = ("data", "lab", "node", "route", "seq", "topic", "ts")

    def __init__(self, route: str, e: Message) -> None:
        self.route = route
        self.seq: int = int(e.get("seq", 0))
        self.ts: str = str(e.get("ts", ""))
        self.topic: str = str(e.get("topic", ""))
        self.lab: str | None = e.get("lab")
        self.node: str | None = e.get("node")
        self.data: Message = e.get("data") or {}

    def __repr__(self) -> str:
        return (
            f"Event(seq={self.seq}, topic={self.topic!r}, node={self.node!r}, data={self.data!r})"
        )


class _Registration:
    def __init__(self, kind: str, name: str, fn: Callable[..., Any], meta: Message) -> None:
        self.kind, self.name, self.fn, self.meta = kind, name, fn, meta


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
        self._urgent: deque[Message] = deque()  # results: never dropped, sent first
        self._registry: dict[tuple[str, str], _Registration] = {}
        self._invokes: deque[Message] = deque()
        self._invoke_cond = threading.Condition()
        self._worker: threading.Thread | None = None
        self._handlers: dict[str, Callable[[Message], None]] = {
            "invoke": self._on_invoke,
            "deliver": self._on_deliver,
        }
        self.routes: list[Message] = []  # routes to this node, from hello_reply
        self._listeners: list[tuple[str | None, Callable[[Event], Any]]] = []
        self._deliveries: deque[Event] = deque(maxlen=10_000)
        self._delivery_cond = threading.Condition()
        self._delivery_thread: threading.Thread | None = None
        self._ack_wanted = 0  # highest seq handled
        self._ack_sent = 0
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

    def inspector(
        self,
        name: str,
        *,
        ui: str = "json",
        description: str = "",
        output_schema: Message | None = None,
    ) -> Callable[[Callable[[], Any]], Callable[[], Any]]:
        """Registers a read-only view of the node's state, pulled by the controller::

            @node.inspector("prb_map", ui="table")
            def prb_map():
                return [{"section": s.id, "prb_start": s.start} for s in sched.sections]

        The function runs on the SDK's worker thread, not the caller's: make what
        it reads thread-safe. It must return something JSON can encode.
        """
        return self._register("inspector", name, ui, description, None, output_schema)

    def action(
        self,
        name: str,
        *,
        ui: str = "json",
        description: str = "",
        input_schema: Message | None = None,
        output_schema: Message | None = None,
    ) -> Callable[[Callable[[Message], Any]], Callable[[Message], Any]]:
        """Registers an operation the controller can call with arguments (a dict).
        The controller checks the arguments against ``input_schema`` first."""
        return self._register("action", name, ui, description, input_schema, output_schema)

    def _register(
        self,
        kind: str,
        name: str,
        ui: str,
        description: str,
        input_schema: Message | None,
        output_schema: Message | None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        if ui not in UI_HINTS:
            raise ValueError(f"ui must be one of {UI_HINTS}")

        def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
            meta: Message = {"name": name, "ui": ui}
            if description or fn.__doc__:
                meta["description"] = description or (fn.__doc__ or "").strip().split("\n")[0]
            if input_schema is not None:
                meta["inputSchema"] = input_schema
            if output_schema is not None:
                meta["outputSchema"] = output_schema
            with self._cond:
                self._registry[(kind, name)] = _Registration(kind, name, fn, meta)
                if self._sock is not None:  # connected: tell the hub now
                    self._urgent.append(self._register_message())
                    self._cond.notify()
            return fn

        return decorate

    def on_event(
        self, topic: str | None = None
    ) -> Callable[[Callable[[Event], Any]], Callable[[Event], Any]]:
        """Receives events that the lab routes to this node (``lab.json``
        ``streams[]``), optionally only one topic::

            @node.on_event("node.log")
            def on_log(ev):
                print(ev.node, ev.data["level"], ev.data["message"])

        Handlers run in delivery order on the SDK's event thread. After a handler
        returns, the event is acknowledged, so after a restart delivery resumes
        after it. An exception in a handler is printed and the event still counts
        as handled.
        """

        def decorate(fn: Callable[[Event], Any]) -> Callable[[Event], Any]:
            self._listeners.append((topic, fn))
            return fn

        return decorate

    def _on_deliver(self, msg: Message) -> None:
        """Reader thread: queue the event for the event thread and keep reading."""
        ev = msg.get("event")
        if not isinstance(ev, dict):
            return
        with self._delivery_cond:
            self._deliveries.append(Event(str(msg.get("route", "")), ev))
            if self._delivery_thread is None:
                self._delivery_thread = threading.Thread(
                    target=self._deliver_loop, name="ranlab-sdk-events", daemon=True
                )
                self._delivery_thread.start()
            self._delivery_cond.notify()

    def _deliver_loop(self) -> None:
        while True:
            with self._delivery_cond:
                while not self._deliveries and not self._closing:
                    self._delivery_cond.wait(0.5)
                if self._closing and not self._deliveries:
                    return
                ev = self._deliveries.popleft()
            for topic, fn in list(self._listeners):
                if topic is None or topic == ev.topic:
                    try:
                        fn(ev)
                    except Exception as e:  # a bad handler must not stop deliveries
                        print(
                            f"ranlab: on_event handler {fn.__name__} raised {e!r}", file=sys.stderr
                        )
            with self._cond:
                self._ack_wanted = max(self._ack_wanted, ev.seq)
                self._cond.notify()

    def _register_message(self) -> Message:
        regs = list(self._registry.values())
        return {
            "type": "register",
            "inspectors": [r.meta for r in regs if r.kind == "inspector"],
            "actions": [r.meta for r in regs if r.kind == "action"],
        }

    def _on_invoke(self, msg: Message) -> None:
        """Called on the reader thread: hand the call to the worker and keep reading."""
        with self._invoke_cond:
            self._invokes.append(msg)
            if self._worker is None:
                self._worker = threading.Thread(
                    target=self._work, name="ranlab-sdk-invoke", daemon=True
                )
                self._worker.start()
            self._invoke_cond.notify()

    def _work(self) -> None:
        """Runs inspectors and actions one at a time, on this thread."""
        while True:
            with self._invoke_cond:
                while not self._invokes and not self._closing:
                    self._invoke_cond.wait(0.5)
                if self._closing and not self._invokes:
                    return
                msg = self._invokes.popleft()
            result: Message = {"type": "result", "id": msg.get("id"), "ok": False}
            reg = self._registry.get((str(msg.get("kind")), str(msg.get("name"))))
            try:
                if reg is None:
                    raise LookupError(f"no {msg.get('kind')} named {msg.get('name')!r}")
                value = reg.fn() if reg.kind == "inspector" else reg.fn(msg.get("args") or {})
                json.dumps(value)  # fail here, with a clear error, if it can't be sent
                result.update(ok=True, result=value)
            except Exception as e:
                result["error"] = f"{type(e).__name__}: {e}"
            with self._cond:
                self._urgent.append(result)
                self._cond.notify()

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
            while (
                self._queue
                or self._urgent
                or self._inflight
                or self._drops
                or self._ack_wanted > self._ack_sent
            ):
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
        with self._invoke_cond:
            self._invoke_cond.notify_all()
        with self._delivery_cond:
            self._delivery_cond.notify_all()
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
        self.routes = list(reply.get("routes") or [])
        level = reply.get("logLevel")
        if level in _RANK:
            self.log_level = level
        with self._cond:
            self._sock = sock
            if self._registry:  # a new session: the hub knows nothing yet
                self._urgent.appendleft(self._register_message())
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
                while (
                    not self._queue
                    and not self._urgent
                    and self._ack_wanted <= self._ack_sent
                    and not self._closing
                    and self._sock is sock
                ):
                    left = next_beat - time.monotonic()
                    if left <= 0:
                        break
                    self._cond.wait(left)
                if self._closing and not self._queue and not self._urgent:
                    return
                if self._sock is not sock:  # the reader saw the connection end
                    return
                urgent = list(self._urgent)
                self._urgent.clear()
                if self._ack_wanted > self._ack_sent:  # many handled events, one ack
                    urgent.append({"type": "ack", "seq": self._ack_wanted})
                    self._ack_sent = self._ack_wanted
                batch = urgent + list(self._queue)
                self._queue.clear()
                self._inflight = len(batch)
                # Drops are reported in the next batch, not only on the 10 s beat:
                # a node that flushes and exits must not take its losses with it.
                drops, beat = 0, time.monotonic() >= next_beat or self._drops > 0
                if beat:
                    drops, self._drops = self._drops, 0
            if beat:
                batch.append({"type": "heartbeat", "drops": drops})
                next_beat = time.monotonic() + self._heartbeat
            try:
                sock.sendall(b"".join(_encode(m) for m in batch))
            except BaseException:
                with self._cond:  # put them back, in order, ahead of newer ones
                    # Results and registrations are per session: the hub that asked
                    # is gone, and a new session re-registers. Reports are kept.
                    keep = [m for m in batch[len(urgent) :] if m["type"] != "heartbeat"]
                    self._queue.extendleft(reversed(keep))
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
    hb = os.environ.get("RANLAB_SDK_HEARTBEAT_MS")  # a testing knob, shared with the C++ SDK
    if hb:
        heartbeat = max(0.01, int(hb) / 1000)
    return Node(p if os.path.exists(p) else None, queue_size=queue_size, heartbeat=heartbeat)

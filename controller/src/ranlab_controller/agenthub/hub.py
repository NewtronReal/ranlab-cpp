"""The agent hub: one listening Unix socket per node (proto/agent.md).

It runs its own asyncio event loop in a dedicated thread. The rest of ranlab-api
calls it from request threads with plain blocking methods (``open_node``,
``close_lab``, ``session``), which hand the work to the hub's loop with
``run_coroutine_threadsafe``. The hub publishes what nodes report to the event
bus, whose ``publish`` is thread-safe.

Identity comes from *which* socket accepted a connection: each listener is bound
to one (lab, node), so a connection on ru1's socket is ru1, whatever it says.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import stat
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from .frames import FrameError, encode, read_frame
from .messages import PROTOCOL, problem
from .routes import Router

log = logging.getLogger("ranlab.agenthub")

SOCKET_NAME = "agent.sock"
CONTAINER_DIR = "/run/ranlab"  # where a node's directory is mounted
MAX_SUN_PATH = 107  # sockaddr_un.sun_path is 108 bytes including the NUL
HELLO_TIMEOUT = 10.0


class Publisher(Protocol):
    def publish(
        self, topic: str, lab: str | None, node: str | None, data: dict[str, Any]
    ) -> Any: ...


class AgentHubError(Exception):
    pass


class NotConnected(AgentHubError):
    """The node has no SDK session."""


class UnknownTarget(AgentHubError):
    """The node registered no inspector or action by that name."""


class Busy(AgentHubError):
    """Too many calls to this node are in flight."""


class InvokeTimeout(AgentHubError):
    pass


class InvokeFailed(AgentHubError):
    """The node ran the call and it raised."""


MAX_PENDING = 16


def default_agent_dir() -> Path:
    if env := os.environ.get("RANLAB_AGENT_DIR"):
        return Path(env)
    if runtime := os.environ.get("XDG_RUNTIME_DIR"):
        return Path(runtime) / "ranlab" / "agents"
    return Path(f"/tmp/ranlab-{os.getuid()}") / "agents"


@dataclass
class Session:
    """A node's connected SDK. Read it through ``AgentHub.session``."""

    lab: str
    node: str
    sdk: str
    version: str
    pid: int
    connected: str
    drops: int = 0
    inspectors: list[dict[str, Any]] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class _Conn:
    session: Session
    writer: asyncio.StreamWriter
    ended: bool = False  # the disconnect event was already published
    pending: dict[int, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)


@dataclass
class _Node:
    lab: str
    node: str
    directory: Path
    log_level: str
    server: asyncio.AbstractServer | None = None
    conn: _Conn | None = None
    tasks: set[asyncio.Task[Any]] = field(default_factory=set)


class AgentHub:
    def __init__(
        self, events: Publisher, directory: Path | None = None, heartbeat: float = 10.0
    ) -> None:
        self._events = events
        self.directory = directory or default_agent_dir()
        self.heartbeat = heartbeat
        self._nodes: dict[tuple[str, str], _Node] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._next_id = 0
        self.router = Router(self)

    # --- lifecycle (any thread) ------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        ready = threading.Event()

        def run() -> None:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            self._loop.call_soon(ready.set)
            self._loop.run_forever()
            self._loop.close()

        self._thread = threading.Thread(target=run, name="ranlab-agenthub", daemon=True)
        self._thread.start()
        ready.wait()
        _private_dir(self.directory)

    def stop(self) -> None:
        if self._thread is None or self._loop is None:
            return
        with contextlib.suppress(Exception):
            self._call(self._close_all(), timeout=10)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)
        self._thread = None

    def __enter__(self) -> AgentHub:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # --- API (any thread) --------------------------------------------------------

    def socket_path(self, lab: str, node: str) -> Path:
        return self.directory / lab / node / SOCKET_NAME

    def open_node(self, lab: str, node: str, log_level: str = "info") -> Path:
        """Starts listening for ``node`` (idempotent). Returns the host directory to
        mount at /run/ranlab in the node's container."""
        return self._call(self._open_node(lab, node, log_level))

    def close_lab(self, lab: str) -> None:
        self._call(self._close_lab(lab))

    def set_routes(self, lab: str, streams: list[Any]) -> None:
        """Installs the lab's stream routes (``lab.json`` ``streams[]``), replacing
        any it had."""
        self._call(self.router.set_routes(lab, list(streams)))

    def routes(self, lab: str) -> list[dict[str, Any]]:
        return [
            {
                **r.describe(),
                "to": r.to_node,
                "queued": len(r.queue),
                "delivered": r.delivered,
                "acked": r.acked,
            }
            for r in self.router.routes.get(lab, [])
        ]

    def invoke(
        self,
        lab: str,
        node: str,
        kind: str,
        name: str,
        args: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> Any:
        """Calls an inspector or action on the node and returns its result.

        Raises NotConnected, UnknownTarget, Busy, InvokeTimeout or InvokeFailed.
        """
        return self._call(self._invoke(lab, node, kind, name, args or {}, timeout), timeout + 5)

    def session(self, lab: str, node: str) -> Session | None:
        n = self._nodes.get((lab, node))
        return n.conn.session if n and n.conn else None

    def nodes(self, lab: str | None = None) -> list[tuple[str, str]]:
        return sorted(k for k in self._nodes if lab is None or k[0] == lab)

    def _call(self, coro: Any, timeout: float = 30) -> Any:
        if self._loop is None:
            coro.close()
            raise AgentHubError("the agent hub is not running")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    # --- on the hub's loop -------------------------------------------------------

    async def _open_node(self, lab: str, node: str, log_level: str) -> Path:
        key = (lab, node)
        if key in self._nodes:
            self._nodes[key].log_level = log_level
            return self._nodes[key].directory
        path = self.socket_path(lab, node)
        if len(os.fsencode(path)) > MAX_SUN_PATH:
            raise AgentHubError(
                f"socket path {path} is {len(os.fsencode(path))} bytes; Unix sockets allow "
                f"{MAX_SUN_PATH}. Use a shorter RANLAB_AGENT_DIR"
            )
        _private_dir(path.parent.parent)  # the lab directory: 0700
        path.parent.mkdir(exist_ok=True)
        path.parent.chmod(0o755)  # mounted into the container
        _remove_stale_socket(path)
        n = _Node(lab, node, path.parent, log_level)
        n.server = await asyncio.start_unix_server(
            lambda r, w: self._track(n, self._serve(n, r, w)), path=str(path)
        )
        path.chmod(0o666)  # any uid inside the container may connect
        self._nodes[key] = n
        log.info("listening for %s/%s on %s", lab, node, path)
        return n.directory

    def _track(self, n: _Node, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        n.tasks.add(task)
        task.add_done_callback(n.tasks.discard)

    def _conn(self, lab: str, node: str) -> _Conn | None:
        n = self._nodes.get((lab, node))
        return n.conn if n else None

    async def _close_lab(self, lab: str) -> None:
        await self.router.close_lab(lab)
        for key in [k for k in self._nodes if k[0] == lab]:
            await self._close_node(self._nodes.pop(key), "lab closed")
        shutil.rmtree(self.directory / lab, ignore_errors=True)

    async def _close_all(self) -> None:
        for lab in {k[0] for k in self._nodes}:
            await self._close_lab(lab)

    async def _close_node(self, n: _Node, reason: str) -> None:
        if n.server is not None:
            n.server.close()
        if n.conn is not None:
            self._end(n, n.conn, reason)
        for t in list(n.tasks):
            t.cancel()
        if n.tasks:
            await asyncio.gather(*n.tasks, return_exceptions=True)

    async def _invoke(
        self, lab: str, node: str, kind: str, name: str, args: dict[str, Any], timeout: float
    ) -> Any:
        n = self._nodes.get((lab, node))
        conn = n.conn if n else None
        if n is None or conn is None:
            raise NotConnected(f"node {node!r} in lab {lab!r} has no SDK connection")
        regs = conn.session.inspectors if kind == "inspector" else conn.session.actions
        if not any(r.get("name") == name for r in regs):
            have = ", ".join(sorted(r["name"] for r in regs)) or "none"
            raise UnknownTarget(f"{node} has no {kind} {name!r} (registered: {have})")
        if len(conn.pending) >= MAX_PENDING:
            raise Busy(f"{node} already has {MAX_PENDING} calls in flight")
        self._next_id += 1
        call_id = self._next_id
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        conn.pending[call_id] = fut
        started = time.monotonic()
        outcome = "ok"
        try:
            msg = {"type": "invoke", "id": call_id, "kind": kind, "name": name, "args": args}
            try:
                await self._send(conn.writer, msg)
                result = await asyncio.wait_for(fut, timeout)
            except TimeoutError:
                outcome = "timeout"
                raise InvokeTimeout(
                    f"{node} didn't answer {kind} {name!r} within {timeout:g} s"
                ) from None
            except (ConnectionError, RuntimeError) as e:
                outcome = "disconnected"
                raise NotConnected(f"{node} disconnected during the call") from e
            if not result.get("ok"):
                outcome = "failed"
                raise InvokeFailed(str(result.get("error") or "the call failed"))
            return result.get("result")
        finally:
            conn.pending.pop(call_id, None)
            self._publish(
                n,
                "node.invoke",
                {
                    "kind": kind,
                    "name": name,
                    "outcome": outcome,
                    "ms": round((time.monotonic() - started) * 1000, 1),
                },
            )

    def _publish(self, n: _Node, topic: str, data: dict[str, Any]) -> None:
        try:
            self._events.publish(topic, n.lab, n.node, data)
        except Exception:  # the hub must outlive a failing subscriber or store
            log.exception("publishing %s for %s/%s failed", topic, n.lab, n.node)

    def _end(self, n: _Node, conn: _Conn, reason: str) -> None:
        """Ends a session: one disconnect event, exactly once."""
        if conn.ended:
            return
        conn.ended = True
        if n.conn is conn:
            n.conn = None
        for fut in conn.pending.values():  # calls waiting on this session can't finish
            if not fut.done():
                fut.set_exception(ConnectionError("node disconnected"))
        conn.writer.close()
        self._publish(n, "node.agent", {"state": "disconnected", "reason": reason})
        log.info("%s/%s disconnected: %s", n.lab, n.node, reason)

    async def _send(self, writer: asyncio.StreamWriter, msg: dict[str, Any]) -> None:
        writer.write(encode(msg))
        await writer.drain()

    async def _error(self, writer: asyncio.StreamWriter, code: str, message: str) -> None:
        with contextlib.suppress(ConnectionError, RuntimeError):
            await self._send(writer, {"type": "error", "code": code, "message": message})

    async def _serve(
        self, n: _Node, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        conn: _Conn | None = None
        heartbeat: asyncio.Task[None] | None = None
        reason = "closed by the node"
        try:
            try:
                hello = await asyncio.wait_for(read_frame(reader), HELLO_TIMEOUT)
            except TimeoutError:
                await self._error(
                    writer, "HELLO_REQUIRED", f"no hello within {HELLO_TIMEOUT:.0f} s"
                )
                return
            if hello is None:
                return
            if hello.get("type") != "hello":
                await self._error(writer, "HELLO_REQUIRED", "the first message must be hello")
                return
            if why := problem(hello):
                await self._error(writer, "BAD_MESSAGE", why)
                return
            if hello["protocol"] != PROTOCOL:
                await self._error(
                    writer,
                    "PROTOCOL",
                    f"protocol {hello['protocol']} is not supported; this hub speaks {PROTOCOL}",
                )
                return

            if n.conn is not None:  # the node restarted: the new connection wins
                self._end(n, n.conn, "replaced by a new connection")
            session = Session(
                n.lab,
                n.node,
                sdk=str(hello["sdk"])[:32],
                version=str(hello.get("version", ""))[:64],
                pid=int(hello.get("pid", 0)) if isinstance(hello.get("pid"), int) else 0,
                connected=datetime.now(UTC).isoformat(timespec="seconds"),
            )
            conn = n.conn = _Conn(session, writer)
            routes = self.router.for_consumer(n.lab, n.node)
            await self._send(
                writer,
                {
                    "type": "hello_reply",
                    "protocol": PROTOCOL,
                    "lab": n.lab,
                    "node": n.node,
                    "logLevel": n.log_level,
                    "routes": [r.describe() for r in routes],
                },
            )
            self._publish(
                n,
                "node.agent",
                {
                    "state": "connected",
                    "sdk": session.sdk,
                    "version": session.version,
                    "pid": session.pid,
                },
            )
            log.info(
                "%s/%s connected: %s SDK %s, pid %d",
                n.lab,
                n.node,
                session.sdk,
                session.version,
                session.pid,
            )
            heartbeat = asyncio.get_running_loop().create_task(self._heartbeats(writer))
            for r in routes:  # resume deliveries from the last ack
                self.router.consumer_connected(r)

            while (msg := await read_frame(reader)) is not None:
                if conn.ended:
                    break
                if why := problem(msg):
                    await self._error(writer, "BAD_MESSAGE", why)
                    continue
                self._handle(n, session, msg)
        except FrameError as e:
            reason = f"protocol error: {e}"
            await self._error(writer, "BAD_FRAME", str(e))
        except (ConnectionError, asyncio.IncompleteReadError):
            reason = "connection lost"
        except asyncio.CancelledError:
            reason = "hub closing"
            raise
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
            if conn is not None:
                self._end(n, conn, reason)
            else:
                writer.close()

    def _handle(self, n: _Node, s: Session, msg: dict[str, Any]) -> None:
        match msg["type"]:
            case "stage":
                self._publish(
                    n,
                    "node.stage",
                    {
                        "name": msg["name"],
                        "status": msg["status"],
                        "detail": msg.get("detail") or {},
                    },
                )
            case "metric":
                self._publish(
                    n,
                    "node.metric",
                    {"name": msg["name"], "value": msg["value"], "labels": msg.get("labels") or {}},
                )
            case "log":
                self._publish(
                    n,
                    "node.log",
                    {
                        "level": msg["level"],
                        "message": msg["message"],
                        "fields": msg.get("fields") or {},
                    },
                )
            case "event":
                self._publish(n, "node.event", {"name": msg["name"], "data": msg.get("data") or {}})
            case "register":
                s.inspectors = list(msg.get("inspectors") or [])
                s.actions = list(msg.get("actions") or [])
                self._publish(
                    n, "node.registry", {"inspectors": s.inspectors, "actions": s.actions}
                )
            case "heartbeat":
                drops = msg.get("drops", 0)
                if drops:
                    s.drops += drops
                    self._publish(n, "node.agent", {"state": "drops", "drops": drops})
            case "hello":
                pass  # a repeated hello changes nothing
            case "result":
                conn = n.conn
                fut = conn.pending.get(msg["id"]) if conn and conn.session is s else None
                if fut is not None and not fut.done():
                    fut.set_result(msg)
                # else: late (timed out) or unknown id: nothing is waiting, drop it
            case "ack":
                self.router.ack(n.lab, n.node, msg["seq"])

    async def _heartbeats(self, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError, RuntimeError):
            while True:
                await asyncio.sleep(self.heartbeat)
                await self._send(writer, {"type": "heartbeat"})


def _private_dir(path: Path) -> None:
    """Creates ``path`` (and parents) and makes it 0700, so other host users can't
    reach the sockets below it."""
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)


def _remove_stale_socket(path: Path) -> None:
    """A socket left by a previous run (crash, kill -9) would make bind() fail
    with EADDRINUSE. Remove it, but only if it really is a socket."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(st.st_mode):
        raise AgentHubError(f"{path} exists and is not a socket; not removing it")
    path.unlink()


__all__ = ["CONTAINER_DIR", "AgentHub", "AgentHubError", "Session", "default_agent_dir"]

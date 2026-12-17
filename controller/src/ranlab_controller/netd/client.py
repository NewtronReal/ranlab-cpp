"""A small blocking client for the ranlab-netd Unix socket.

Each frame is a 4-byte big-endian length and a UTF-8 JSON payload. A stream
socket may return fewer bytes than asked for, so reads loop until a frame is
complete (``_recv_exact``); ``sendall`` does the same for writes.
"""

from __future__ import annotations

import itertools
import json
import os
import socket
import struct
import threading
from typing import Any

DEFAULT_SOCKET = "/run/ranlab/netd.sock"
MAX_PAYLOAD = 1 << 20
PROTOCOL = 1
MAX_FDS = 16  # descriptors one response may carry (capture_window: one per segment)


class NetdUnavailable(Exception):
    """netd could not be reached (not running, wrong socket, no permission)."""


class NetdError(Exception):
    """netd answered with an error."""

    def __init__(self, op: str, code: str, errno: int, message: str) -> None:
        super().__init__(f"{op}: {message} [{code}]")
        self.op = op
        self.code = code
        self.errno = errno
        self.message = message


class NetdClient:
    def __init__(self, path: str | None = None, timeout: float = 30.0) -> None:
        self.path = path or os.environ.get("RANLAB_NETD_SOCKET", DEFAULT_SOCKET)
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._ids = itertools.count(1)
        self._lock = threading.Lock()  # one request at a time per connection
        self._fds: list[int] = []  # descriptors received with the current response

    # -- connection ----------------------------------------------------------------

    def connect(self) -> None:
        if self._sock is not None:
            return
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        try:
            s.connect(self.path)
        except FileNotFoundError:
            s.close()
            raise NetdUnavailable(
                f"no ranlab-netd socket at {self.path}; is ranlab-netd running?"
            ) from None
        except OSError as e:
            s.close()
            raise NetdUnavailable(f"cannot connect to ranlab-netd at {self.path}: {e}") from e
        self._sock = s

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def __enter__(self) -> NetdClient:
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- requests ------------------------------------------------------------------

    def call(self, op: str, **args: Any) -> dict[str, Any]:
        """Sends one request and returns its ``result``; raises NetdError on failure."""
        result, fds = self.call_with_fds(op, **args)
        for fd in fds:  # not expected here: don't leak them
            os.close(fd)
        return result

    def call_with_fds(self, op: str, **args: Any) -> tuple[dict[str, Any], list[int]]:
        """Like call(), and also returns the file descriptors netd attached to the
        response (SCM_RIGHTS). The caller owns them and must close them."""
        with self._lock:
            self._fds = []
            self.connect()
            assert self._sock is not None
            req_id = next(self._ids)
            payload = json.dumps({"id": req_id, "op": op, "args": args}).encode()
            try:
                self._sock.sendall(struct.pack(">I", len(payload)) + payload)
                resp = self._read_frame()
            except (OSError, ConnectionError) as e:
                self.close()
                self._close_fds()
                raise NetdUnavailable(f"lost connection to ranlab-netd during {op}: {e}") from e
            fds, self._fds = self._fds, []
        try:
            return self._check(op, req_id, resp), fds
        except BaseException:
            for fd in fds:
                os.close(fd)
            raise

    def _check(self, op: str, req_id: int, resp: dict[str, Any]) -> dict[str, Any]:
        err = resp.get("error") or {}
        if resp.get("id") is None and err.get("code") == "EACCES":
            raise NetdUnavailable(err.get("message", "access denied"))
        if resp.get("id") != req_id:
            self.close()
            raise NetdUnavailable(f"{op}: reply id {resp.get('id')} does not match {req_id}")
        if not resp.get("ok"):
            raise NetdError(op, err.get("code", "?"), err.get("errno", 0), err.get("message", ""))
        return resp["result"]

    def _read_frame(self) -> dict[str, Any]:
        (n,) = struct.unpack(">I", self._recv_exact(4))
        if n > MAX_PAYLOAD:
            raise ConnectionError(f"frame of {n} bytes exceeds the 1 MiB limit")
        return json.loads(self._recv_exact(n))

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        buf = bytearray()
        while len(buf) < n:
            # recvmsg, not recv: descriptors arrive as ancillary ("control") data
            # next to the bytes, and recv() would silently drop them.
            # MSG_CMSG_CLOEXEC: received descriptors are close-on-exec, so a child
            # process (docker, tshark) never inherits them by accident.
            chunk, ancdata, flags, _ = self._sock.recvmsg(
                n - len(buf), socket.CMSG_SPACE(MAX_FDS * 4), socket.MSG_CMSG_CLOEXEC
            )
            for level, kind, data in ancdata:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    usable = len(data) - len(data) % 4
                    self._fds.extend(struct.unpack(f"{usable // 4}i", data[:usable]))
            if flags & socket.MSG_CTRUNC:
                self._close_fds()
                raise ConnectionError("netd sent more descriptors than this client accepts")
            if not chunk:
                raise ConnectionError("ranlab-netd closed the connection")
            buf += chunk
        return bytes(buf)

    def _close_fds(self) -> None:
        for fd in self._fds:
            os.close(fd)
        self._fds = []

    # -- operations (thin wrappers, so callers get names and keyword checking) ------

    def hello(self) -> dict[str, Any]:
        r = self.call("hello")
        if r.get("protocol") != PROTOCOL:
            raise NetdUnavailable(
                f"ranlab-netd speaks protocol {r.get('protocol')}, this client {PROTOCOL}"
            )
        return r

    def ensure_switch(self, lab: str, switch: str) -> dict[str, Any]:
        return self.call("ensure_switch", lab=lab, switch=switch)

    def delete_switch(self, lab: str, switch: str) -> dict[str, Any]:
        return self.call("delete_switch", lab=lab, switch=switch)

    def ensure_port(self, **args: Any) -> dict[str, Any]:
        return self.call("ensure_port", **args)

    def delete_port(self, lab: str, node: str, iface: str) -> dict[str, Any]:
        return self.call("delete_port", lab=lab, node=node, iface=iface)

    def list(self, lab: str | None = None) -> list[dict[str, Any]]:
        return self.call("list", **({"lab": lab} if lab else {}))["links"]

    def teardown(self, lab: str) -> list[str]:
        return self.call("teardown", lab=lab)["deleted"]

    def capture_start(self, lab: str, node: str, iface: str) -> dict[str, Any]:
        return self.call("capture_start", lab=lab, node=node, iface=iface)

    def ensure_impairment(self, **args: Any) -> dict[str, Any]:
        """tc netem on the port (``reconcile.impairment_args``); no settings = none."""
        return self.call("ensure_impairment", **args)

    def capture_stop(self, lab: str, node: str, iface: str) -> dict[str, Any]:
        return self.call("capture_stop", lab=lab, node=node, iface=iface)

    def capture_window(self, lab: str, node: str, iface: str) -> list[tuple[int, int]]:
        """The port's pcapng ring: (file descriptor, bytes to read) per segment,
        oldest first. The caller closes the descriptors."""
        result, fds = self.call_with_fds("capture_window", lab=lab, node=node, iface=iface)
        sizes = [s["bytes"] for s in result["segments"]]
        if len(fds) != len(sizes):
            for fd in fds:
                os.close(fd)
            raise NetdUnavailable(f"capture_window: {len(fds)} descriptors for {len(sizes)}")
        return list(zip(fds, sizes, strict=True))

    def capture_stats(self, lab: str | None = None) -> list[dict[str, Any]]:
        return self.call("capture_stats", **({"lab": lab} if lab else {}))["ports"]

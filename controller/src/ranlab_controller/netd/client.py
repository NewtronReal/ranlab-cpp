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
        with self._lock:
            self.connect()
            assert self._sock is not None
            req_id = next(self._ids)
            payload = json.dumps({"id": req_id, "op": op, "args": args}).encode()
            try:
                self._sock.sendall(struct.pack(">I", len(payload)) + payload)
                resp = self._read_frame()
            except (OSError, ConnectionError) as e:
                self.close()
                raise NetdUnavailable(f"lost connection to ranlab-netd during {op}: {e}") from e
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
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("ranlab-netd closed the connection")
            buf += chunk
        return bytes(buf)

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

    def capture_stop(self, lab: str, node: str, iface: str) -> dict[str, Any]:
        return self.call("capture_stop", lab=lab, node=node, iface=iface)

    def capture_stats(self, lab: str | None = None) -> list[dict[str, Any]]:
        return self.call("capture_stats", **({"lab": lab} if lab else {}))["ports"]

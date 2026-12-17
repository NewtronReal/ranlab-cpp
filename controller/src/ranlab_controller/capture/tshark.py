"""Deep decode with tshark, on demand, over a few frames.

tshark knows thousands of protocols (eCPRI, O-RAN fronthaul, PTP, NETCONF over
SSH framing, ...). Running it is a subprocess call with untrusted input (captured
frames, a user's display filter), so:

* **No shell.** An argument list, so a filter can't become a command.
* **The filter is one argument.** It goes to ``-Y`` by itself. The frame window is
  chosen *before* tshark runs: we hand it a pcapng holding only those frames. A
  filter like ``1) || (1`` therefore can't widen the window.
* **No name resolution** (``-n``): decoding never makes DNS queries.
* **No personal configuration.** ``WIRESHARK_CONFIG_DIR`` points at an empty
  temporary directory, so no user preferences or personal (Lua) plugins load.
* **Bounded.** A timeout kills the whole process group, and the output is capped.
* **Not as root.** When the API runs as root (its container image does, beside
  the Docker socket), tshark runs as ``nobody`` without root's supplementary
  groups: a dissector bug must not reach the Docker or netd sockets.

``-T ek`` prints newline-delimited JSON (made for Elasticsearch bulk import): an
``{"index": ...}`` line, then ``{"timestamp", "layers": {...}}`` per frame. Field
names are ``<protocol>_<field>`` with dots made underscores, e.g.
``ecpri_ecpri_type`` or ``ptp_ptp_v2_messagetype``.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
from typing import Any

from .pcapng import Packet, write_packets

TIMEOUT = 20.0
EXIT_INVALID_FILTER = 4  # tshark's exit status for a display filter it can't parse
MAX_OUTPUT = 16 << 20
MAX_FILTER = 256
NOBODY = 65534  # uid and gid of nobody/nogroup (Linux convention)


class TsharkError(Exception):
    """tshark failed (or its output made no sense)."""


class TsharkMissing(TsharkError):
    """No tshark to run."""


class FilterError(TsharkError):
    """The display filter is not valid."""


def tshark_path() -> str | None:
    """$RANLAB_TSHARK, else tshark on PATH; None when it isn't an executable file."""
    path = os.environ.get("RANLAB_TSHARK") or shutil.which("tshark")
    return path if path and os.path.isfile(path) and os.access(path, os.X_OK) else None


def check_filter(display_filter: str) -> None:
    if len(display_filter) > MAX_FILTER:
        raise FilterError(f"display filter longer than {MAX_FILTER} characters")
    if not display_filter.isprintable():
        raise FilterError("display filter has control characters")


def decode(
    frames: list[tuple[int, Packet]],
    display_filter: str | None = None,
    timeout: float = TIMEOUT,
) -> list[dict[str, Any]]:
    """Decodes ``frames`` ((ring index, packet) pairs, in order) with tshark.
    Returns ``[{"index", "timestamp", "layers"}]`` for the frames the filter keeps."""
    exe = tshark_path()
    if exe is None:
        raise TsharkMissing("tshark is not installed (dnf install wireshark-cli)")
    if display_filter:
        check_filter(display_filter)
    if not frames:
        return []
    pcap = write_packets([p for _, p in frames], interface=frames[0][1].interface)
    args = [exe, "-n", "-r", "-", "-T", "ek"]
    if display_filter:
        args += ["-Y", display_filter]
    with tempfile.TemporaryDirectory(prefix="ranlab-tshark-") as cfg:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": cfg,
            "WIRESHARK_CONFIG_DIR": cfg,
            "LC_ALL": "C.UTF-8",
        }
        drop: dict[str, Any] = {}
        if os.geteuid() == 0:
            try:
                os.chown(cfg, NOBODY, NOBODY)  # its HOME and working directory
            except OSError:
                # EINVAL: a user namespace that doesn't map nobody (unshare -r).
                # "Root" there is an ordinary user outside it: nothing to drop.
                pass
            else:
                drop = {"user": NOBODY, "group": NOBODY, "extra_groups": []}
        # A new session: a timeout can kill tshark and anything it started.
        proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=cfg,
            start_new_session=True,
            **drop,
        )
        try:
            out, err = proc.communicate(pcap, timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise TsharkError(f"tshark took longer than {timeout:g} s") from None
    message = err.decode("utf-8", "replace").strip()
    if proc.returncode != 0:
        if display_filter and proc.returncode == EXIT_INVALID_FILTER:
            # tshark's message points at the bad spot; keep it whole (it's multi-line).
            raise FilterError(message.removeprefix("tshark: ") or "invalid display filter")
        raise TsharkError(f"tshark exited with {proc.returncode}: {message[-500:]}")
    if len(out) > MAX_OUTPUT:
        raise TsharkError(f"tshark printed more than {MAX_OUTPUT} bytes")
    return _parse_ek(out, [i for i, _ in frames])


def _parse_ek(out: bytes, indices: list[int]) -> list[dict[str, Any]]:
    result = []
    for line in out.splitlines():
        if not line.strip():
            continue
        try:
            doc = json.loads(line)
        except json.JSONDecodeError as e:
            raise TsharkError(f"tshark printed something that isn't JSON: {e}") from e
        layers = doc.get("layers")
        if not isinstance(layers, dict):
            continue  # the {"index": ...} lines between documents
        try:
            number = int(layers["frame"]["frame_frame_number"])  # 1-based in our file
            index = indices[number - 1]
        except (KeyError, TypeError, ValueError, IndexError) as e:
            raise TsharkError(f"tshark output without a usable frame number: {e}") from e
        result.append({"index": index, "timestamp": doc.get("timestamp"), "layers": layers})
    return result

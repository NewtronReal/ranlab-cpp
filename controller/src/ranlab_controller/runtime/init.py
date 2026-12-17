"""Putting ranlab-init (Phase 11) in front of a node's command.

The static binary is bind-mounted read-only into the container at
/ranlab/init and made the entrypoint:

    /ranlab/init -w fh0 -w mp0 -- <the node's command>

It must be statically linked: the container's image has its own C library
(or none), so a host binary linked against the host's glibc would fail there
with a confusing "no such file or directory".
"""

from __future__ import annotations

import os
import struct
from pathlib import Path

CONTAINER_PATH = "/ranlab/init"
_REPO = Path(__file__).resolve().parents[4]
_CANDIDATES = (_REPO / "build" / "init-static" / "ranlab-init",)

PT_INTERP = 3  # ELF program header type: "this binary needs a dynamic loader"


class InitBinaryError(Exception):
    pass


def is_static_elf(path: Path) -> bool:
    """True for an ELF executable without a dynamic loader (no PT_INTERP header)."""
    with path.open("rb") as f:
        ident = f.read(16)
        if ident[:4] != b"\x7fELF":
            return False
        is64 = ident[4] == 2
        endian = "<" if ident[5] == 1 else ">"
        if is64:
            f.seek(0x20)
            (phoff,) = struct.unpack(endian + "Q", f.read(8))
            f.seek(0x36)
        else:
            f.seek(0x1C)
            (phoff,) = struct.unpack(endian + "I", f.read(4))
            f.seek(0x2A)
        phentsize, phnum = struct.unpack(endian + "HH", f.read(4))
        for i in range(phnum):
            f.seek(phoff + i * phentsize)
            (p_type,) = struct.unpack(endian + "I", f.read(4))
            if p_type == PT_INTERP:
                return False
    return True


def find_init_binary() -> Path | None:
    """RANLAB_INIT_BINARY if set (must exist and be static), else the repo build, else None.

    RANLAB_INIT_BINARY=off means no init: commands run directly, without waiting
    for interfaces. That is for fabrics that only pretend (scripts/fake-netd.py
    --dry-fabric), where the interfaces never appear and init would give up.

    The path is always made absolute: Docker treats a bind-mount source without a
    leading "/" as the name of a volume, not as a file.
    """
    explicit = os.environ.get("RANLAB_INIT_BINARY")
    if explicit == "off":
        return None
    if explicit:
        p = Path(explicit).resolve()
        if not p.is_file():
            raise InitBinaryError(f"RANLAB_INIT_BINARY={explicit} does not exist")
        if not is_static_elf(p):
            raise InitBinaryError(
                f"{explicit} is dynamically linked; containers need a static ranlab-init "
                "(make init-static)"
            )
        return p
    for p in _CANDIDATES:
        if p.is_file() and is_static_elf(p):
            return p.resolve()
    return None


def wrap_command(wait_ifaces: list[str], command: tuple[str, ...]) -> tuple[str, ...]:
    args: list[str] = []
    for iface in wait_ifaces:
        args += ["-w", iface]
    return (*args, "--", *command)

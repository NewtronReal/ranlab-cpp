"""Reading .rlpkg zips as untrusted input.

A zip is a list of entries, each with a *name chosen by whoever made the zip*,
declared sizes, flags, and Unix mode bits. Every one of those can be hostile:

* names like ``../../.bashrc``, ``/etc/passwd`` or ``..\\x`` escape the target
  directory when extracted naively ("zip slip");
* a symlink entry ``ctx -> /`` followed by ``ctx/etc/...`` writes through the link;
* two entries with the same name: tools disagree on which one wins, so what was
  validated may not be what gets used;
* a few KB can decompress to gigabytes ("zip bomb");
* encrypted entries can't be inspected.

So: check every entry *before* extracting anything, never trust a declared size
while reading (count the bytes actually produced), and build output paths from
validated components only.
"""

from __future__ import annotations

import hashlib
import io
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

MANIFEST = "node.json"
CHUNK = 64 * 1024


class PackageError(Exception):
    """The package is unsafe or malformed. ``problems`` lists every reason found."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Limits:
    max_zip_bytes: int = 64 << 20  # the .rlpkg file itself
    max_files: int = 2000
    max_total_bytes: int = 256 << 20  # sum of uncompressed sizes
    max_file_bytes: int = 128 << 20
    max_manifest_bytes: int = 1 << 20
    max_name_len: int = 255
    max_depth: int = 32


@dataclass
class PackageArchive:
    """A package whose every entry passed the checks. Read files only through it."""

    data: bytes
    sha256: str
    files: dict[str, int] = field(default_factory=dict)  # name -> declared size
    executable: frozenset[str] = frozenset()
    limits: Limits = field(default_factory=Limits)

    def read(self, name: str) -> bytes:
        """One file's content, counting real bytes against its declared size."""
        if name not in self.files:
            raise PackageError([f"{name}: not in the package"])
        limit = min(self.files[name], self.limits.max_file_bytes)
        with zipfile.ZipFile(io.BytesIO(self.data)) as zf, zf.open(name) as f:
            return _read_capped(f, limit, name)

    def manifest(self) -> bytes:
        if self.files.get(MANIFEST, 0) > self.limits.max_manifest_bytes:
            raise PackageError([f"{MANIFEST}: larger than {self.limits.max_manifest_bytes} bytes"])
        return self.read(MANIFEST)

    def extract(self, dest: Path) -> None:
        """Writes every file under ``dest`` (which must be empty or not exist)."""
        dest.mkdir(parents=True, exist_ok=True)
        if any(dest.iterdir()):
            raise PackageError([f"{dest}: extraction target is not empty"])
        root = dest.resolve()
        for name in self.files:
            # Built from validated components, then checked again: defence in depth.
            target = root.joinpath(*PurePosixPath(name).parts)
            if not target.resolve().is_relative_to(root):
                raise PackageError([f"{name}: would be written outside {dest}"])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.read(name))
            target.chmod(0o755 if name in self.executable else 0o644)


def _read_capped(f: io.BufferedIOBase, limit: int, name: str) -> bytes:
    out = bytearray()
    while chunk := f.read(CHUNK):
        out += chunk
        if len(out) > limit:
            raise PackageError([f"{name}: decompresses to more than its declared size"])
    return bytes(out)


def _check_name(name: str, limits: Limits) -> str | None:
    """None if the entry name is safe, else why not."""
    if not name or name in (".", "./"):
        return "empty entry name"
    if "\x00" in name:
        return "NUL byte in entry name"
    if "\\" in name:
        return "backslash in entry name (Windows separator; could hide '..')"
    if len(name) > limits.max_name_len:
        return "entry name too long"
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        return "absolute path"
    parts = name.rstrip("/").split("/")
    if any(p == ".." for p in parts):
        return "'..' path component"
    if any(p in ("", ".") for p in parts):
        return "empty or '.' path component"
    if len(parts) > limits.max_depth:
        return "too deeply nested"
    return None


def open_package(source: bytes | Path, limits: Limits | None = None) -> PackageArchive:
    """Checks a .rlpkg completely and returns it, or raises PackageError with every problem."""
    lim = limits or Limits()
    if isinstance(source, Path):
        if source.stat().st_size > lim.max_zip_bytes:
            raise PackageError([f"package file larger than {lim.max_zip_bytes} bytes"])
        data = source.read_bytes()
    else:
        data = source
    if len(data) > lim.max_zip_bytes:
        raise PackageError([f"package file larger than {lim.max_zip_bytes} bytes"])
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise PackageError([f"not a zip file: {e}"]) from e

    problems: list[str] = []
    files: dict[str, int] = {}
    executable: set[str] = set()
    seen: set[str] = set()
    with zf:
        infos = zf.infolist()
        if len(infos) > lim.max_files:
            raise PackageError([f"{len(infos)} entries; the limit is {lim.max_files}"])
        total = 0
        for info in infos:
            # zipfile cuts names at the first NUL byte; orig_filename is the name as
            # stored. Check that one, or "node.json\0x" would pass as "node.json".
            name = info.orig_filename
            why = _check_name(name, lim)
            if why:
                problems.append(f"{name!r}: {why}")
                continue
            key = name.rstrip("/")
            if key in seen:
                problems.append(f"{name!r}: duplicate entry")
                continue
            seen.add(key)
            if info.flag_bits & 0x1:
                problems.append(f"{name!r}: encrypted entries are not allowed")
                continue
            # Unix mode, when the zip was made on Unix. Some tools (Python's zipfile
            # among them) store permission bits with no file-type bits: type 0 means
            # "unknown", treated as a regular file. A type that is present must be a
            # regular file or a directory.
            mode = info.external_attr >> 16
            ftype = stat.S_IFMT(mode)
            if ftype == stat.S_IFLNK:
                problems.append(f"{name!r}: symlinks are not allowed")
                continue
            if ftype not in (0, stat.S_IFREG, stat.S_IFDIR):
                problems.append(f"{name!r}: special files are not allowed")
                continue
            if info.is_dir():
                continue
            if info.file_size > lim.max_file_bytes:
                problems.append(
                    f"{name!r}: {info.file_size} bytes; the limit is {lim.max_file_bytes}"
                )
                continue
            total += info.file_size
            files[name] = info.file_size
            if mode & 0o111:
                executable.add(name)
        if total > lim.max_total_bytes:
            problems.append(f"uncompressed size {total} bytes; the limit is {lim.max_total_bytes}")
        if MANIFEST not in files and not problems:
            problems.append(f"{MANIFEST} is missing at the top level")
    if problems:
        raise PackageError(problems)

    pkg = PackageArchive(
        data=data,
        sha256=hashlib.sha256(data).hexdigest(),
        files=files,
        executable=frozenset(executable),
        limits=lim,
    )
    # Read everything once now: CRC errors and lying sizes surface at import time,
    # not halfway through a build.
    for name in files:
        try:
            pkg.read(name)
        except zipfile.BadZipFile as e:
            problems.append(f"{name!r}: corrupt ({e})")
        except PackageError as e:
            problems += e.problems
    if problems:
        raise PackageError(problems)
    return pkg

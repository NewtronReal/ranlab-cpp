"""``ranlab pkg build DIR``: validate a package directory and zip it reproducibly.

Reproducible: the same directory always yields byte-identical zips, hence the
same sha256. Entries are sorted, timestamps fixed (1980-01-01, the earliest a
zip can store), and modes normalized to 0644/0755. Packages are identified by
that digest, so a rebuild that changes nothing doesn't look like a new package.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import zipfile
from pathlib import Path
from posixpath import normpath

from .archive import MANIFEST, PackageArchive, PackageError, open_package
from .manifest import Manifest, check_capabilities, parse_manifest

FIXED_TIME = (1980, 1, 1, 0, 0, 0)
SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules"}


def collect(directory: Path) -> list[tuple[str, Path, bool]]:
    """(zip name, path, executable) for every file; refuses symlinks and special files."""
    out: list[tuple[str, Path, bool]] = []
    problems: list[str] = []
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for d in dirs:
            if (Path(root) / d).is_symlink():
                problems.append(f"{Path(root, d).relative_to(directory)}: symlinks are not allowed")
        for f in sorted(files):
            p = Path(root) / f
            rel = p.relative_to(directory).as_posix()
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode):
                problems.append(f"{rel}: symlinks are not allowed")
            elif not stat.S_ISREG(st.st_mode):
                problems.append(f"{rel}: special files are not allowed")
            elif not rel.endswith(".rlpkg"):
                out.append((rel, p, bool(st.st_mode & 0o111)))
    if problems:
        raise PackageError(problems)
    return sorted(out)


def python_sdk_files() -> dict[str, bytes] | None:
    """The installed ranlab Python SDK (package ``ranlab``) as {relative name: bytes},
    or None if it isn't installed."""
    spec = importlib.util.find_spec("ranlab")
    if spec is None or not spec.submodule_search_locations:
        return None
    root = Path(next(iter(spec.submodule_search_locations)))
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and (p.suffix == ".py" or p.name == "py.typed")
    }


def sdk_entries(directory: Path, names: set[str]) -> dict[str, bytes]:
    """Files to add so the image can ``import ranlab``.

    A manifest with ``sdk.language: python`` gets the installed SDK at
    ``<build context>/ranlab/``, unless the package ships its own copy there.
    The source directory is never modified; the files go into the zip only.
    """
    try:
        doc = json.loads((directory / MANIFEST).read_text())
    except (OSError, ValueError):
        return {}  # parse_manifest reports it properly later
    sdk, build = doc.get("sdk") or {}, doc.get("build") or {}
    if sdk.get("language") != "python" or not build:
        return {}
    context = normpath(str(build.get("context", ".")).strip("/"))
    prefix = "" if context == "." else context + "/"
    if f"{prefix}ranlab/__init__.py" in names:
        return {}
    files = python_sdk_files()
    if files is None:
        if sdk.get("required"):
            raise PackageError(
                [
                    "node.json requires the ranlab Python SDK, which isn't installed here "
                    "(pip install -e sdk/python), and the package has no "
                    f"{prefix}ranlab/ of its own"
                ]
            )
        return {}
    return {f"{prefix}ranlab/{name}": data for name, data in files.items()}


def build_package(directory: Path) -> tuple[bytes, Manifest, PackageArchive]:
    entries = collect(directory)
    if not any(name == MANIFEST for name, _, _ in entries):
        raise PackageError([f"{directory}: no {MANIFEST}"])
    files = [(name, path.read_bytes(), exe) for name, path, exe in entries]
    files += [(n, d, False) for n, d in sdk_entries(directory, {n for n, _, _ in entries}).items()]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name, data, exe in sorted(files):
            info = zipfile.ZipInfo(name, FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | (0o755 if exe else 0o644)) << 16
            info.create_system = 3  # Unix, so readers honour the mode bits
            zf.writestr(info, data)
    data = buf.getvalue()
    # Check the result exactly as an importer would: same code, same rules.
    archive = open_package(data)
    manifest = parse_manifest(archive.manifest(), set(archive.files))
    check_capabilities(manifest)
    return data, manifest, archive

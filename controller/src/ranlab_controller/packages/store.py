"""Imported packages: files stored by sha256, metadata in SQLite.

A ``name@version`` is immutable once imported. Importing the same bytes again
is a no-op; different bytes under an existing version are refused, so
``dummy-oru@1.2.0`` means one exact thing on every machine that has it.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ..store import Database
from .archive import PackageArchive, PackageError, open_package
from .manifest import Manifest, check_capabilities, parse_manifest


class PackageConflict(Exception):
    pass


class PackageNotFound(Exception):
    pass


@dataclass(frozen=True)
class PackageRecord:
    name: str
    version: str
    sha256: str
    kind: str
    manifest: Manifest
    imported: str

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"


def default_package_dir(db_path: Path) -> Path:
    """$RANLAB_PACKAGES, else a ``packages`` directory next to the database."""
    env = os.environ.get("RANLAB_PACKAGES")
    return Path(env) if env else db_path.parent / "packages"


def parse_ref(ref: str) -> tuple[str, str]:
    name, sep, version = ref.partition("@")
    if not sep or not name or not version:
        raise PackageNotFound(f"package reference {ref!r} must look like name@version")
    return name, version


class PackageStore:
    def __init__(self, db: Database, directory: Path) -> None:
        self._db = db
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def import_bytes(self, data: bytes) -> tuple[PackageRecord, bool]:
        """Checks and stores a package. Returns (record, created)."""
        archive = open_package(data)
        manifest = parse_manifest(archive.manifest(), set(archive.files))
        check_capabilities(manifest)
        existing = self._get(manifest.name, manifest.version)
        if existing is not None:
            if existing.sha256 == archive.sha256:
                return existing, False
            raise PackageConflict(
                f"{manifest.ref} is already imported with different content "
                f"(sha256 {existing.sha256[:12]}, this one {archive.sha256[:12]}); "
                "publish a new version instead"
            )
        self._write_file(archive)
        record = PackageRecord(
            manifest.name,
            manifest.version,
            archive.sha256,
            manifest.kind,
            manifest,
            datetime.now(UTC).isoformat(timespec="seconds"),
        )
        with self._db.lock:
            self._db.conn.execute(
                "INSERT INTO packages (name, version, sha256, kind, manifest, imported) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    record.name,
                    record.version,
                    record.sha256,
                    record.kind,
                    json.dumps(manifest.raw),
                    record.imported,
                ),
            )
        return record, True

    def get(self, ref: str) -> PackageRecord:
        name, version = parse_ref(ref)
        record = self._get(name, version)
        if record is None:
            raise PackageNotFound(f"package {ref} is not imported (ranlab pkg import <file>)")
        return record

    def list(self) -> list[PackageRecord]:
        with self._db.lock:
            rows = self._db.conn.execute("SELECT * FROM packages ORDER BY name, version").fetchall()
        return [_record(r) for r in rows]

    def open(self, record: PackageRecord) -> PackageArchive:
        """The stored zip, re-checked (and its digest verified) on every open."""
        path = self.path(record.sha256)
        try:
            archive = open_package(path)
        except FileNotFoundError as e:
            raise PackageNotFound(f"{record.ref}: file {path} is missing from the store") from e
        if archive.sha256 != record.sha256:
            raise PackageError([f"{record.ref}: {path} was modified (digest mismatch)"])
        return archive

    def path(self, sha256: str) -> Path:
        return self.directory / f"{sha256}.rlpkg"

    def _get(self, name: str, version: str) -> PackageRecord | None:
        with self._db.lock:
            row = self._db.conn.execute(
                "SELECT * FROM packages WHERE name = ? AND version = ?", (name, version)
            ).fetchone()
        return _record(row) if row else None

    def _write_file(self, archive: PackageArchive) -> None:
        # Write to a temporary file, then rename: a crash leaves either no file or a
        # complete one, never half a package under its final name.
        target = self.path(archive.sha256)
        if target.exists():
            return
        fd, tmp = tempfile.mkstemp(dir=self.directory, suffix=".partial")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(archive.data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def _record(row) -> PackageRecord:  # sqlite3.Row
    return PackageRecord(
        row["name"],
        row["version"],
        row["sha256"],
        row["kind"],
        Manifest(json.loads(row["manifest"])),
        row["imported"],
    )

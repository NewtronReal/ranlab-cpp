"""Malicious .rlpkg zips must all be rejected, for the right reason."""

from __future__ import annotations

import io
import stat
import struct
import zipfile
from pathlib import Path

import pytest
from ranlab_controller.packages import Limits, PackageError, open_package

MANIFEST = b'{"schemaVersion": "0.1"}'


def make_zip(
    entries: list[tuple[str | zipfile.ZipInfo, bytes]], compress: int = zipfile.ZIP_DEFLATED
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compress) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def entry(name: str, mode: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name)
    info.external_attr = mode << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def rejected(data: bytes, limits: Limits | None = None) -> str:
    with pytest.raises(PackageError) as e:
        open_package(data, limits)
    return str(e.value)


def test_a_good_package_opens_and_extracts(tmp_path: Path):
    data = make_zip(
        [
            ("node.json", MANIFEST),
            ("context/app.py", b"print('hi')\n"),
            (entry("context/run.sh", stat.S_IFREG | 0o755), b"#!/bin/sh\n"),
            ("context/", b""),
        ]
    )
    pkg = open_package(data)
    assert pkg.manifest() == MANIFEST
    assert set(pkg.files) == {"node.json", "context/app.py", "context/run.sh"}
    assert len(pkg.sha256) == 64
    pkg.extract(tmp_path / "out")
    assert (tmp_path / "out/context/app.py").read_text() == "print('hi')\n"
    assert (tmp_path / "out/context/run.sh").stat().st_mode & 0o777 == 0o755
    assert (tmp_path / "out/node.json").stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("../evil", "'..' path component"),
        ("context/../../evil", "'..' path component"),
        ("/etc/cron.d/evil", "absolute path"),
        ("C:/Windows/evil", "absolute path"),
        ("..\\evil", "backslash"),
        ("context//x", "empty or '.' path component"),
        ("./node2.json", "empty or '.' path component"),
        ("a/" * 40 + "x", "too deeply nested"),
        ("x" * 300, "entry name too long"),
    ],
)
def test_path_traversal_and_odd_names(name: str, reason: str):
    msg = rejected(make_zip([("node.json", MANIFEST), (name, b"x")]))
    assert reason in msg


def test_nul_byte_in_name():
    # zipfile cuts names at NUL when writing, so patch the bytes like an attacker would.
    data = make_zip([("node.json", MANIFEST), ("evilXjson", b"x")], zipfile.ZIP_STORED)
    data = data.replace(b"evilXjson", b"evil\x00json")
    assert "NUL byte in entry name" in rejected(data)
    # The dangerous form: a name that a NUL-truncating reader sees as node.json.
    data = make_zip([("node.json", MANIFEST), ("node.jsonXx", b"{}")], zipfile.ZIP_STORED)
    assert "NUL byte" in rejected(data.replace(b"node.jsonXx", b"node.json\x00x"))


def test_symlink_entry():
    link = entry("context/etc", stat.S_IFLNK | 0o777)
    assert "symlinks are not allowed" in rejected(
        make_zip([("node.json", MANIFEST), (link, b"/etc")])
    )


def test_device_and_fifo_entries():
    for kind in (stat.S_IFCHR, stat.S_IFIFO, stat.S_IFSOCK):
        dev = entry("context/dev", kind | 0o600)
        assert "special files" in rejected(make_zip([("node.json", MANIFEST), (dev, b"")]))


def test_duplicate_names():
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns "Duplicate name"
        data = make_zip([("node.json", MANIFEST), ("node.json", b'{"evil": true}')])
    assert "duplicate entry" in rejected(data)


def test_encrypted_entry():
    data = bytearray(make_zip([("node.json", MANIFEST), ("secret", b"x")], zipfile.ZIP_STORED))
    # Set bit 0 ("encrypted") of the general-purpose flags in every central directory record.
    i = 0
    while (i := data.find(b"PK\x01\x02", i)) != -1:
        flags = struct.unpack_from("<H", data, i + 8)[0]
        struct.pack_into("<H", data, i + 8, flags | 1)
        i += 4
    assert "encrypted entries are not allowed" in rejected(bytes(data))


def test_too_many_files():
    entries = [("node.json", MANIFEST)] + [(f"f{i}", b"") for i in range(20)]
    assert "the limit is 10" in rejected(make_zip(entries), Limits(max_files=10))


def test_zip_bomb_by_declared_size_is_refused_without_inflating():
    bomb = b"\0" * (4 << 20)  # 4 MiB of zeros compresses to a few KB
    data = make_zip([("node.json", MANIFEST), ("bomb", bomb)])
    assert len(data) < 20_000
    msg = rejected(data, Limits(max_total_bytes=1 << 20, max_file_bytes=8 << 20))
    assert "uncompressed size" in msg


def test_zip_bomb_with_a_lying_header_is_caught_while_reading():
    data = bytearray(make_zip([("node.json", MANIFEST), ("bomb", b"\0" * (4 << 20))]))
    # Claim the bomb is only 100 bytes, in the central directory (what readers trust).
    i = data.find(b"PK\x01\x02", data.find(b"bomb") - 200)
    while (i := data.find(b"PK\x01\x02", i)) != -1:
        name_len = struct.unpack_from("<H", data, i + 28)[0]
        if bytes(data[i + 46 : i + 46 + name_len]) == b"bomb":
            struct.pack_into("<I", data, i + 24, 100)  # uncompressed size
            break
        i += 4
    # zipfile stops inflating at the declared 100 bytes, so the 4 MiB never exist in
    # memory; the CRC-32 of those 100 bytes then doesn't match. (_read_capped is a
    # second, independent limit.)
    assert "'bomb': corrupt (Bad CRC-32" in rejected(bytes(data))


def test_oversized_package_file():
    assert "package file larger" in rejected(
        make_zip([("node.json", MANIFEST)]), Limits(max_zip_bytes=10)
    )


def test_not_a_zip_and_missing_manifest():
    assert "not a zip file" in rejected(b"hello")
    assert "node.json is missing" in rejected(make_zip([("context/x", b"")]))
    assert "node.json is missing" in rejected(make_zip([("sub/node.json", MANIFEST)]))


def test_all_problems_are_reported_at_once():
    link = entry("l", stat.S_IFLNK | 0o777)
    err = None
    try:
        open_package(make_zip([("node.json", MANIFEST), ("../a", b""), ("/b", b""), (link, b"/")]))
    except PackageError as e:
        err = e
    assert err is not None and len(err.problems) == 3


def test_extract_refuses_a_non_empty_target(tmp_path: Path):
    pkg = open_package(make_zip([("node.json", MANIFEST)]))
    (tmp_path / "keep").write_text("mine")
    with pytest.raises(PackageError, match="not empty"):
        pkg.extract(tmp_path)
    assert (tmp_path / "keep").read_text() == "mine"

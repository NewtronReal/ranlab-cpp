#!/usr/bin/env python3
"""Checks that a release tag matches every version written in the source.

    scripts/check-version.py v0.1.0        (or 0.1.0, or v0.2.0-rc.1)

The tag is semver (``1.2.3`` or ``1.2.3-rc.1``). Python packages spell the same
version the PEP 440 way (``1.2.3rc1``), npm the semver way. A release whose
images say one version and whose API reports another is a support nightmare, so
the release workflow runs this first and stops on any mismatch.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+))?$")
PEP440_PRE = {"alpha": "a", "beta": "b", "rc": "rc"}


def expected(tag: str) -> tuple[str, str]:
    """(semver, PEP 440) spellings of the tag's version."""
    m = SEMVER.match(tag)
    if not m:
        raise SystemExit(f"check-version: {tag!r} is not vMAJOR.MINOR.PATCH[-(alpha|beta|rc).N]")
    major, minor, patch, pre, n = m.groups()
    core = f"{major}.{minor}.{patch}"
    if pre is None:
        return core, core
    return f"{core}-{pre}.{n}", f"{core}{PEP440_PRE[pre]}{n}"


def found() -> dict[str, tuple[str, str]]:
    """Where the app's version is written: (version, which spelling it uses)."""
    pyproject = tomllib.loads((ROOT / "controller/pyproject.toml").read_text())
    init = (ROOT / "controller/src/ranlab_controller/__init__.py").read_text()
    dunder = re.search(r'^__version__ = "([^"]+)"$', init, re.M)
    web = json.loads((ROOT / "web/package.json").read_text())
    return {
        "controller/pyproject.toml": (pyproject["project"]["version"], "pep440"),
        "controller/src/ranlab_controller/__init__.py": (
            dunder.group(1) if dunder else "?",
            "pep440",
        ),
        "web/package.json": (web["version"], "semver"),
    }


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    semver, pep440 = expected(argv[1])
    bad = [
        f"  {where}: {have} (expected {semver if style == 'semver' else pep440})"
        for where, (have, style) in found().items()
        if have != (semver if style == "semver" else pep440)
    ]
    if bad:
        print(f"check-version: the source doesn't say {semver}:", *bad, sep="\n", file=sys.stderr)
        return 1
    print(f"check-version: {semver} everywhere")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

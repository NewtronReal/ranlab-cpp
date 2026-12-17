"""The ``ranlab`` command line.

ranlab version             print the version
ranlab validate FILE...    check lab files without deploying them
ranlab up FILE             start a lab's containers (the fabric follows in Phase 12)
ranlab down LAB            remove a lab, given its file or its name
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TextIO

from . import __version__
from .lab import LabFileError, LabValidationError, load

EXIT_OK = 0  # success
EXIT_INVALID = 1  # ran fine, but the input is wrong
EXIT_USAGE = 2  # the command line itself is wrong (argparse also uses 2)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ranlab", description="ranlab: an O-RAN node lab")
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")
    sub.add_parser("version", help="print the version")
    v = sub.add_parser("validate", help="check lab files without deploying them")
    v.add_argument("files", nargs="+", metavar="FILE")
    u = sub.add_parser("up", help="start a lab")
    u.add_argument("file", metavar="FILE")
    d = sub.add_parser("down", help="remove a lab")
    d.add_argument("lab", metavar="LAB", help="lab file or lab name")
    return p


def run(argv: list[str], stdout: TextIO, stderr: TextIO) -> int:
    """``main`` without side effects: returns an exit code, so tests can call it."""
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:  # argparse exits on bad usage or --help
        return int(e.code or 0)

    if args.command == "version":
        print(f"ranlab {__version__}", file=stdout)
        return EXIT_OK
    if args.command == "up":
        return _up(args.file, stdout, stderr)
    if args.command == "down":
        return _down(args.lab, stdout, stderr)
    return _validate(args.files, stdout, stderr)


def _load_or_report(f: str, stderr: TextIO):  # -> Lab | None
    try:
        return load(f)
    except LabValidationError as e:
        print(f"FAIL  {f}: {len(e.problems)} problem(s)", file=stderr)
        for p in e.problems:
            print(f"      {p}", file=stderr)
    except (OSError, LabFileError) as e:
        print(f"FAIL  {f}: {e}", file=stderr)
    return None


def _up(f: str, stdout: TextIO, stderr: TextIO) -> int:
    # Imported here so `ranlab validate` works without docker-py installed.
    from .runtime import DockerRuntime, RuntimeError_, container_spec

    lab = _load_or_report(f, stderr)
    if lab is None:
        return EXIT_INVALID
    try:
        rt = DockerRuntime()
        rt.ensure_network(lab.name)
        for node in lab.nodes:
            c = rt.ensure_node(container_spec(lab, node))
            print(f"{node.name:<16} {c.name:<32} pid {c.pid}", file=stdout)
    except RuntimeError_ as e:
        print(f"ranlab up: {e}", file=stderr)
        return EXIT_INVALID
    print(f"lab {lab.name!r} is up ({len(lab.nodes)} nodes)", file=stdout)
    return EXIT_OK


def _down(target: str, stdout: TextIO, stderr: TextIO) -> int:
    from .runtime import DockerRuntime, RuntimeError_

    name = target
    if Path(target).exists():
        lab = _load_or_report(target, stderr)
        if lab is None:
            return EXIT_INVALID
        name = lab.name
    try:
        removed = DockerRuntime().remove_lab(name)
    except RuntimeError_ as e:
        print(f"ranlab down: {e}", file=stderr)
        return EXIT_INVALID
    print(f"lab {name!r} is down ({removed} containers removed)", file=stdout)
    return EXIT_OK


def _validate(files: list[str], stdout: TextIO, stderr: TextIO) -> int:
    code = EXIT_OK
    for f in files:
        lab = _load_or_report(f, stderr)
        if lab is None:
            code = EXIT_INVALID
        else:
            print(
                f"ok    {f} (lab {lab.name!r}: {len(lab.nodes)} nodes, {len(lab.links)} links)",
                file=stdout,
            )
    return code


def main() -> None:
    sys.exit(run(sys.argv[1:], sys.stdout, sys.stderr))

"""The ``ranlab`` command line.

ranlab version             print the version
ranlab validate FILE...    check lab files without deploying them
"""

from __future__ import annotations

import argparse
import sys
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
    return _validate(args.files, stdout, stderr)


def _validate(files: list[str], stdout: TextIO, stderr: TextIO) -> int:
    code = EXIT_OK
    for f in files:
        try:
            lab = load(f)
        except LabValidationError as e:
            code = EXIT_INVALID
            print(f"FAIL  {f}: {len(e.problems)} problem(s)", file=stderr)
            for p in e.problems:
                print(f"      {p}", file=stderr)
        except (OSError, LabFileError) as e:
            code = EXIT_INVALID
            print(f"FAIL  {f}: {e}", file=stderr)
        else:
            print(
                f"ok    {f} (lab {lab.name!r}: {len(lab.nodes)} nodes, {len(lab.links)} links)",
                file=stdout,
            )
    return code


def main() -> None:
    sys.exit(run(sys.argv[1:], sys.stdout, sys.stderr))

"""Errors raised while loading a lab."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Problem:
    """One thing wrong with a lab file.

    ``path`` is a JSON Pointer to the offending value, e.g. ``/links/2/node``;
    an empty path means the top level.
    """

    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path or '(top level)'}: {self.message}"


class LabFileError(Exception):
    """The file cannot be used at all: too large, or not JSON."""


class LabValidationError(Exception):
    """The file is JSON but breaks the schema or the semantic rules.

    It lists every problem found, not just the first.
    """

    def __init__(self, problems: list[Problem], file: str = "") -> None:
        super().__init__(problems)
        self.problems = problems
        self.file = file

    def __str__(self) -> str:
        lines = [f"{self.file or 'lab'}: {len(self.problems)} problem(s)"]
        lines += [f"  {p}" for p in self.problems]
        return "\n".join(lines)

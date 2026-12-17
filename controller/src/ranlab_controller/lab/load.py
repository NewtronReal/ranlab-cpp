"""Read, check and decode lab files."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError as PydanticValidationError

from ..schemas import lab_validator
from .errors import LabFileError, LabValidationError, Problem
from .models import Lab
from .semantic import check_semantics

MAX_FILE_SIZE = 1 << 20  # 1 MiB: lab files are small; a huge one is a mistake or an attack

# Replace the library's generic message for rules where it only names the keyword.
# Keys are the end of the failing rule's location inside lab.schema.json.
_HINTS = {
    "properties/nodes/items/oneOf": (
        'a node needs exactly one of "package" or "image" ("command" only with "image")'
    ),
    "properties/links/items/then/not": 'an access port takes "vlan", not "vlans"',
    "properties/links/items/else/not": 'a trunk port takes "vlans", not "vlan"',
}


def load(path: str | Path) -> Lab:
    """Read, check and decode the lab file at ``path``.

    Raises:
        FileNotFoundError / OSError: the file cannot be read.
        LabFileError: too large, or not JSON.
        LabValidationError: breaks the schema or the semantic rules.
    """
    path = Path(path)
    with path.open("rb") as f:
        data = f.read(MAX_FILE_SIZE + 1)
    if len(data) > MAX_FILE_SIZE:
        raise LabFileError(f"{path} is larger than {MAX_FILE_SIZE} bytes")
    try:
        return parse(data)
    except LabValidationError as e:
        e.file = str(path)
        raise


def parse(data: bytes | str) -> Lab:
    """Check and decode a lab from JSON. See :func:`load` for the errors."""
    # 1. Structure: JSON Schema.
    try:
        doc = json.loads(data)
    except json.JSONDecodeError as e:
        raise LabFileError(f"not valid JSON: {e}") from e
    if problems := _schema_problems(doc):
        raise LabValidationError(problems)

    # 2. Decode into typed models. The schema already rejected unknown fields,
    # so a failure here means the schema and the models have drifted apart.
    try:
        lab = Lab.model_validate(doc)
    except PydanticValidationError as e:
        raise RuntimeError(f"lab passed the schema but not the model (drift?): {e}") from e

    # 3. Meaning: cross-references and duplicates.
    if problems := check_semantics(lab):
        raise LabValidationError(problems)
    return lab


def _schema_problems(doc: object) -> list[Problem]:
    problems = []
    for err in sorted(lab_validator().iter_errors(doc), key=lambda e: list(e.absolute_path)):
        path = "".join(f"/{p}" for p in err.absolute_path)
        rule = "/".join(str(p) for p in err.schema_path)
        message = next((hint for key, hint in _HINTS.items() if rule.endswith(key)), err.message)
        problems.append(Problem(path, message))
    return problems

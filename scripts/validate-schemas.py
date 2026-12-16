#!/usr/bin/env python3
"""Check the JSON Schemas, the examples, and the schema test fixtures.

Usage: python3 -I scripts/validate-schemas.py [-v]

- Every schema in schema/ must itself be a valid draft 2020-12 schema.
- Every example must validate: examples/labs/*.json, examples/nodes/*/node.json.
- schema/testdata/<kind>/valid/*.json must validate.
- schema/testdata/<kind>/invalid/*.json must FAIL. Each one breaks a single rule,
  and -v prints the error so you can check it failed for the right reason.

Exits 1 if anything is wrong.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = ROOT / "schema"


def load_json(path: Path) -> object:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def build_validators() -> dict[str, Draft202012Validator]:
    """Return one validator per top-level schema, with $refs between files resolved."""
    schemas = {p.name: load_json(p) for p in sorted(SCHEMA_DIR.glob("*.schema.json"))}
    for name, schema in schemas.items():
        Draft202012Validator.check_schema(schema)  # raises if the schema itself is malformed
    # The registry maps each schema's $id to its contents, so that
    # "common.schema.json#/$defs/vlanId" resolves without any network access.
    registry = Registry().with_resources(
        (schema["$id"], Resource.from_contents(schema)) for schema in schemas.values()
    )
    return {
        kind: Draft202012Validator(schemas[f"{kind}.schema.json"], registry=registry)
        for kind in ("lab", "node")
    }


def first_error(validator: Draft202012Validator, doc: object) -> str | None:
    errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
    if not errors:
        return None
    e = errors[0]
    where = "/".join(str(p) for p in e.absolute_path) or "(top level)"
    return f"{where}: {e.message}"


def main() -> int:
    verbose = "-v" in sys.argv[1:]
    validators = build_validators()
    problems = 0
    checked = 0

    def check(kind: str, path: Path, expect_valid: bool) -> None:
        nonlocal problems, checked
        checked += 1
        rel = path.relative_to(ROOT)
        try:
            doc = load_json(path)
        except json.JSONDecodeError as exc:
            print(f"FAIL  {rel}: not valid JSON ({exc})")
            problems += 1
            return
        err = first_error(validators[kind], doc)
        if expect_valid and err:
            print(f"FAIL  {rel}: should be valid, but {err}")
            problems += 1
        elif not expect_valid and not err:
            print(f"FAIL  {rel}: should be rejected, but it validates")
            problems += 1
        elif verbose:
            note = f"  -> {err}" if err else ""
            print(f"ok    {rel}{note}")

    for path in sorted((ROOT / "examples" / "labs").glob("*.json")):
        check("lab", path, expect_valid=True)
    for path in sorted((ROOT / "examples" / "nodes").glob("*/node.json")):
        check("node", path, expect_valid=True)
    for kind in ("lab", "node"):
        for path in sorted((SCHEMA_DIR / "testdata" / kind / "valid").glob("*.json")):
            check(kind, path, expect_valid=True)
        for path in sorted((SCHEMA_DIR / "testdata" / kind / "invalid").glob("*.json")):
            check(kind, path, expect_valid=False)

    status = "all good" if problems == 0 else f"{problems} problem(s)"
    print(f"schema check: {checked} files, {status}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

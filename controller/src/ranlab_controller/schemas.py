"""Find and compile ranlab's JSON Schemas.

The schemas live in the repo's top-level schema/ directory. An installed wheel
carries a copy inside the package; a development checkout uses the repo copy.
"""

from __future__ import annotations

import json
import os
from functools import cache
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

LAB_SCHEMA_ID = "https://schemas.ranlab.invalid/0.1/lab.schema.json"
NODE_SCHEMA_ID = "https://schemas.ranlab.invalid/0.1/node.schema.json"


def schema_dir() -> Path:
    """Return the directory holding *.schema.json.

    Order: $RANLAB_SCHEMA_DIR, the copy inside an installed wheel, then the
    nearest schema/ directory above this file (a source checkout).
    """
    if env := os.environ.get("RANLAB_SCHEMA_DIR"):
        return Path(env)
    here = Path(__file__).resolve().parent
    if (here / "schema" / "lab.schema.json").is_file():
        return here / "schema"
    for parent in here.parents:
        if (parent / "schema" / "lab.schema.json").is_file():
            return parent / "schema"
    raise FileNotFoundError("cannot find ranlab's schema/ directory; set RANLAB_SCHEMA_DIR")


@cache  # compiled once per process, like sync.OnceValues in the Go version
def _validators() -> dict[str, Draft202012Validator]:
    schemas = {}
    for path in sorted(schema_dir().glob("*.schema.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(doc)
        schemas[doc["$id"]] = doc
    # Each schema is registered under its $id, so cross-file $refs resolve
    # locally and nothing is fetched from the network.
    registry = Registry().with_resources(
        (sid, Resource.from_contents(doc)) for sid, doc in schemas.items()
    )
    return {
        sid: Draft202012Validator(schemas[sid], registry=registry)
        for sid in (LAB_SCHEMA_ID, NODE_SCHEMA_ID)
    }


def lab_validator() -> Draft202012Validator:
    return _validators()[LAB_SCHEMA_ID]


def node_validator() -> Draft202012Validator:
    return _validators()[NODE_SCHEMA_ID]

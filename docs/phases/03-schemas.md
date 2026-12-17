# Phase 3: schemas

## What was built
`schema/common.schema.json`, `lab.schema.json`, `node.schema.json` (JSON Schema draft
2020-12), example labs and a node manifest, 24 fixtures under `schema/testdata/`, and
`scripts/validate-schemas.py` (`make schema-check`).

## Concepts
- **Schema = contract.** The same files are used by Python (controller), tests, editors
  and later the frontend. Unknown fields are errors (`additionalProperties: false`).
- Keywords used: `$id`/`$ref` (reuse across files), `oneOf` (package *or* image),
  `if/then/else` (access needs `vlan`, trunk needs `vlans`), `dependentRequired`,
  `uniqueItems`, `pattern`.
- **Structure vs meaning.** The schema checks each value; cross-references (does
  `link.node` exist?) are checked in code (Phase 4).
- **Portable regexes.** No lookarounds: some engines (Go's RE2, many others) lack them.

## Problems hit
- A capability pattern accepted `CAP_NET_RAW`; fixed with `not: {pattern: "^CAP_"}`.
- `rlbr-<lab>` exceeds the 15-character interface-name limit; bridge names are hashed.
- Phase 1 needs plain containers before packages exist; labs accept `image`.

## Debugging
- `make schema-check` or `.venv/bin/python scripts/validate-schemas.py -v` shows why
  each invalid fixture fails.
- Add a fixture that breaks exactly one rule when you add a rule.

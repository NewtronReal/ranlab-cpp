# Phase 4: lab loader (Python)

## What was built
`controller/src/ranlab_controller/lab/`: `load()` reads at most 1 MiB, validates against
the schema, decodes into Pydantic models, fills defaults, then runs semantic checks.
`ranlab validate FILE...` reports every problem with a JSON Pointer path. 39 pytest cases.
(Phase 4 was first written in Go; see ADR 0001/0002.)

## Concepts
- **Three stages:** structure (schema) → typed decode (Pydantic, `extra="forbid"`
  catches schema/model drift) → meaning (`semantic.py`).
- **Collect all errors** instead of stopping at the first: one `LabValidationError`
  with a list of `Problem(path, message)`.
- **`referencing.Registry`** resolves `$ref` between local schema files, no network.
- **Testable CLI:** `run(argv, stdout, stderr) -> int`; `main()` only calls `sys.exit`.
  Exit codes: 0 ok, 1 invalid input, 2 usage.
- **pytest parametrize** for table-driven tests; shared fixtures keep verdicts identical
  across implementations.

## Problems hit
- Hatchling refuses `readme = "../README.md"` (outside the project); `controller/` has its own.
- The first wheel shipped test fixtures; now only the three schema files are included.

## Debugging
- `.venv/bin/ranlab validate path/to/lab.json`
- `.venv/bin/pytest controller -k semantic -vv` runs a subset verbosely.
- `python -c "from ranlab_controller.schemas import schema_dir; print(schema_dir())"`
  shows which schema directory is in use (`RANLAB_SCHEMA_DIR` overrides it).

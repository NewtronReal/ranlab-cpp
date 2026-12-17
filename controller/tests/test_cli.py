"""CLI tests: a port of the Go prototype's cmd/ranlab/main_test.go."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from ranlab_controller.cli import EXIT_INVALID, EXIT_OK, EXIT_USAGE, run

REPO = Path(__file__).resolve().parents[2]
GOOD = str(REPO / "examples" / "labs" / "two-node-vlan.json")
BAD = str(REPO / "schema" / "testdata" / "lab" / "invalid" / "vlan-4095.json")


@pytest.mark.parametrize(
    ("args", "want_code", "want_stdout", "want_stderr"),
    [
        pytest.param([], EXIT_USAGE, "", "", id="no args"),
        pytest.param(["deploy"], EXIT_USAGE, "", "", id="unknown command"),
        pytest.param(["version"], EXIT_OK, "ranlab ", "", id="version"),
        pytest.param(["validate"], EXIT_USAGE, "", "", id="validate without files"),
        pytest.param(
            ["validate", GOOD], EXIT_OK, "lab 'two-node-vlan': 3 nodes, 3 links", "", id="good lab"
        ),
        pytest.param(["validate", BAD], EXIT_INVALID, "", "/links/0/vlan", id="bad lab"),
        pytest.param(
            ["validate", "nope.json"], EXIT_INVALID, "", "No such file", id="missing file"
        ),
        pytest.param(["validate", GOOD, BAD], EXIT_INVALID, "ok ", "FAIL", id="one bad file fails"),
    ],
)
def test_run(args, want_code, want_stdout, want_stderr, capsys) -> None:
    out, err = io.StringIO(), io.StringIO()
    assert run(args, out, err) == want_code
    assert want_stdout in out.getvalue()
    assert want_stderr in err.getvalue()

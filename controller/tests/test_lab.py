"""Lab loader tests: a port of the Go prototype's internal/lab/load_test.go."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ranlab_controller.lab import (
    MAX_FILE_SIZE,
    LabFileError,
    LabValidationError,
    load,
    parse,
)
from ranlab_controller.lab.models import DEFAULT_DRIVER, DEFAULT_MTU

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = sorted((REPO / "examples" / "labs").glob("*.json"))
VALID = sorted((REPO / "schema" / "testdata" / "lab" / "valid").glob("*.json"))
INVALID = sorted((REPO / "schema" / "testdata" / "lab" / "invalid").glob("*.json"))


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_examples_load(path: Path) -> None:
    load(path)


def test_two_node_vlan_contents() -> None:
    lab = load(REPO / "examples" / "labs" / "two-node-vlan.json")
    assert (lab.name, len(lab.nodes), len(lab.links)) == ("two-node-vlan", 3, 3)
    assert lab.switches[0].driver == DEFAULT_DRIVER  # defaults were filled in
    assert lab.links[0].mtu == DEFAULT_MTU
    assert lab.links[2].vlan == 200
    assert lab.links[0].id == "a:eth1"


def test_fh_smoke_stream_from_keyword() -> None:
    lab = load(REPO / "examples" / "labs" / "fh-smoke.json")
    assert lab.streams[0].from_.nodes == ["ru1"]  # "from" in JSON, from_ in Python
    assert lab.impairments[0].jitter_us == 5  # "jitterUs" in JSON
    gm = lab.streams[1]  # the demo's clock: the grandmaster's own events to the O-DU
    assert (gm.name, gm.from_.nodes, gm.from_.topics, gm.to.node) == (
        "gm-announce-to-du",
        ["gm"],
        ["node.event"],
        "du1",
    )


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.name)
def test_schema_fixtures_valid(path: Path) -> None:
    load(path)


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.name)
def test_schema_fixtures_invalid(path: Path) -> None:
    with pytest.raises(LabValidationError):
        load(path)


BASE = {
    "schemaVersion": "0.1",
    "name": "t",
    "switches": [{"name": "sw0"}],
    "nodes": [{"name": "a", "image": "alpine"}, {"name": "b", "image": "alpine"}],
    "links": [
        {"node": "a", "iface": "eth1", "switch": "sw0", "mode": "access", "vlan": 100},
        {"node": "b", "iface": "eth1", "switch": "sw0", "mode": "access", "vlan": 100},
    ],
}


def variant(**top_level) -> dict:
    """A deep copy of BASE with some top-level fields replaced or added."""
    lab = json.loads(json.dumps(BASE))
    lab.update(top_level)
    return lab


def with_link(i: int, **fields) -> dict:
    lab = variant()
    lab["links"][i].update(fields)
    return lab


def with_node(i: int, **fields) -> dict:
    lab = variant()
    lab["nodes"][i].update(fields)
    return lab


STREAM = {"name": "s", "from": {"nodes": ["a"], "topics": ["node.log"]}, "to": {"node": "b"}}


@pytest.mark.parametrize(
    ("doc", "want_path", "want_msg"),
    [
        pytest.param(
            with_node(1, name="a"), "/nodes/1/name", "duplicate name 'a'", id="duplicate node"
        ),
        pytest.param(
            with_link(1, node="zz"), "/links/1/node", "unknown node 'zz'", id="unknown node"
        ),
        pytest.param(
            with_link(0, switch="sw9"),
            "/links/0/switch",
            "unknown switch 'sw9'",
            id="unknown switch",
        ),
        pytest.param(
            with_link(1, node="a"),
            "/links/1/iface",
            "port a:eth1 is already wired by /links/0",
            id="port wired twice",
        ),
        pytest.param(
            variant(impairments=[{"node": "a", "iface": "fh0", "delayUs": 5}]),
            "/impairments/0",
            "no link for port a:fh0",
            id="impairment on unwired port",
        ),
        pytest.param(
            variant(streams=[{**STREAM, "from": {"nodes": ["x"], "topics": ["node.log"]}}]),
            "/streams/0/from/nodes/0",
            "unknown node 'x'",
            id="stream from unknown node",
        ),
        pytest.param(
            variant(streams=[{**STREAM, "to": {"node": "a"}}]),
            "/streams/0/from/nodes/0",
            "cannot stream to itself",
            id="stream to itself",
        ),
        pytest.param(
            with_link(0, vlans=[100]),
            "/links/0",
            'an access port takes "vlan", not "vlans"',
            id="hint: access port with vlans",
        ),
        pytest.param(
            with_node(0, package="p@1.0.0"),
            "/nodes/0",
            'exactly one of "package" or "image"',
            id="hint: package and image",
        ),
    ],
)
def test_semantic_and_hints(doc: dict, want_path: str, want_msg: str) -> None:
    with pytest.raises(LabValidationError) as exc:
        parse(json.dumps(doc))
    assert any(p.path == want_path and want_msg in p.message for p in exc.value.problems), str(
        exc.value
    )


def test_reports_every_problem() -> None:
    lab = variant()
    lab["links"][0]["node"] = "x"
    lab["links"][1]["node"] = "y"
    with pytest.raises(LabValidationError) as exc:
        parse(json.dumps(lab))
    assert len(exc.value.problems) == 2


def test_not_json() -> None:
    with pytest.raises(LabFileError):
        parse('{ "schemaVersion": ')


def test_missing_file() -> None:
    with pytest.raises(FileNotFoundError):
        load("does-not-exist.json")


def test_file_too_large(tmp_path: Path) -> None:
    big = tmp_path / "big.json"
    big.write_bytes(b" " * (MAX_FILE_SIZE + 1))
    with pytest.raises(LabFileError, match="larger than"):
        load(big)

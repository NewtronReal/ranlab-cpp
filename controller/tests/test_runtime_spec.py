"""ContainerSpec decisions: no Docker needed."""

import pytest
from ranlab_controller.lab import parse
from ranlab_controller.runtime import (
    LABEL_LAB,
    LABEL_MANAGED,
    LABEL_NODE,
    RuntimeError_,
    container_name,
    container_spec,
    mgmt_network_name,
)

LAB = {
    "schemaVersion": "0.1",
    "name": "demo",
    "switches": [{"name": "sw0"}],
    "nodes": [
        {
            "name": "a",
            "image": "alpine:3.20",
            "command": ["sleep", "infinity"],
            "env": {"FOO": "1"},
        },
        {"name": "b", "image": "alpine:3.20"},
    ],
}


def _lab(**changes):
    import json

    doc = json.loads(json.dumps(LAB))
    doc.update(changes)
    return parse(json.dumps(doc))


def test_names():
    assert mgmt_network_name("demo") == "ranlab-mgmt-demo"
    assert container_name("demo", "a") == "ranlab-demo-a"


def test_spec_fields():
    lab = _lab()
    s = container_spec(lab, lab.nodes[0])
    assert s.name == "ranlab-demo-a"
    assert s.hostname == "a"
    assert s.network == "ranlab-mgmt-demo"
    assert s.command == ("sleep", "infinity")
    assert dict(s.env) == {"RANLAB_LAB": "demo", "RANLAB_NODE": "a", "FOO": "1"}
    assert dict(s.labels) == {LABEL_MANAGED: "true", LABEL_LAB: "demo", LABEL_NODE: "a"}
    assert container_spec(lab, lab.nodes[1]).command is None  # image default


def test_node_env_cannot_hide_identity_but_can_override():
    # Node env is applied last on purpose: a node may override RANLAB_* for testing.
    lab = _lab(nodes=[{"name": "a", "image": "x", "env": {"RANLAB_NODE": "zzz"}}])
    assert dict(container_spec(lab, lab.nodes[0]).env)["RANLAB_NODE"] == "zzz"


def test_digest_is_stable_and_sensitive():
    lab = _lab()
    a1 = container_spec(lab, lab.nodes[0])
    a2 = container_spec(_lab(), _lab().nodes[0])
    assert a1.digest() == a2.digest()
    assert len(a1.digest()) == 16
    changed = _lab(nodes=[{**LAB["nodes"][0], "command": ["sleep", "5"]}, LAB["nodes"][1]])
    assert container_spec(changed, changed.nodes[0]).digest() != a1.digest()
    assert container_spec(lab, lab.nodes[0], cap_add=("NET_ADMIN",)).digest() != a1.digest()


def test_unresolved_package_node_is_an_error():
    lab = _lab(nodes=[{"name": "ru1", "package": "dummy-oru@0.1.0"}])
    with pytest.raises(RuntimeError_, match="was not resolved"):
        container_spec(lab, lab.nodes[0])

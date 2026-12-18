"""The 5G example packages (examples/nodes/{open5gs-core,ocudu-gnb,srsue}) and
their shared wrapper, ran_node.py, without the 5G programs themselves.

The sample lines are the programs' own output formats, from their source
(Open5GS src/amf/*.c, OCUDU lib/ngap/gateways/n2_connection_client_factory.cpp
and apps/services/application_message_banners.h) and the OCUDU srsUE tutorial.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
NODES = REPO / "examples" / "nodes"
PACKAGES = ["open5gs-core", "ocudu-gnb", "srsue"]
LAB = REPO / "examples" / "labs" / "ocudu-zmq.json"


def wrapper() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "ran_node", NODES / "ocudu-gnb/context/ran_node.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ran_node"] = mod  # @dataclass looks its module up while the class is made
    spec.loader.exec_module(mod)
    return mod


ran = wrapper()


def role(pkg: str) -> dict:
    return json.loads((NODES / pkg / "context/role.json").read_text())


def manifest(pkg: str) -> dict:
    return json.loads((NODES / pkg / "node.json").read_text())


def test_every_package_carries_the_same_wrapper() -> None:
    copies = {pkg: (NODES / pkg / "context/ran_node.py").read_bytes() for pkg in PACKAGES}
    assert len(set(copies.values())) == 1, "copy ocudu-gnb/context/ran_node.py to the others"


@pytest.mark.parametrize("pkg", PACKAGES)
def test_role_stages_are_the_manifest_stages_after_boot(pkg: str) -> None:
    stages = [r["stage"] for r in role(pkg)["stages"]]
    assert ["boot", *stages] == manifest(pkg)["stages"]
    for f in role(pkg).get("failures", []):
        assert f["stage"] in stages
    assert manifest(pkg)["health"]["stage"] in stages


@pytest.mark.parametrize("pkg", PACKAGES)
def test_templates_render_from_the_defaults_alone(pkg: str) -> None:
    r = ran.load_role(role(pkg))
    values = ran.settings(r, {})
    for src, _ in r.templates:
        text = (NODES / pkg / "context" / Path(src).name).read_text()
        out = ran.render(text, values)
        assert "${" not in out and not re.search(r"\$[A-Z_]", out)
    # every default is used somewhere: an unused one is a setting that does nothing
    used = "".join(
        (NODES / pkg / "context" / Path(src).name).read_text() for src, _ in r.templates
    ) + json.dumps(role(pkg).get("setup", []))
    for name in values:
        assert f"${name}" in used or f"${{{name}}}" in used, f"{pkg}: {name} is never used"


@pytest.mark.parametrize("pkg", PACKAGES)
def test_the_dockerfile_copies_every_file_the_role_needs(pkg: str) -> None:
    dockerfile = (NODES / pkg / "Dockerfile").read_text()
    r = role(pkg)
    wanted = {Path(t["src"]).name for t in r.get("templates", [])}
    wanted |= {Path(a[0]).name for a in r.get("setup", []) if a[0].startswith("/opt/ran/")}
    wanted |= {Path(a).name for a in r["command"] if a.startswith("/opt/ran/")}
    wanted |= {"ran_node.py", "role.json"}
    for name in wanted:
        assert (NODES / pkg / "context" / name).is_file(), name
        assert name in dockerfile, f"{pkg}/Dockerfile does not copy {name}"


def test_render_refuses_a_missing_setting() -> None:
    with pytest.raises(KeyError):
        ran.render("addr: ${AMF_ADDR}", {})


def test_node_env_overrides_defaults_but_adds_nothing() -> None:
    r = ran.load_role(role("ocudu-gnb"))
    got = ran.settings(r, {"AMF_ADDR": "192.0.2.9", "PATH": "/bin"})
    assert got["AMF_ADDR"] == "192.0.2.9"
    assert "PATH" not in got


def test_addresses_from_env() -> None:
    env = {
        "RAN_ADDR_n3": "10.53.2.1/24",
        "RAN_ADDR_n2": "10.53.1.1/24, fd00::1/64",
        "RAN_ADDR_x": " ",
    }
    assert ran.addresses(env) == {"n2": ["10.53.1.1/24", "fd00::1/64"], "n3": ["10.53.2.1/24"]}


def test_lab_addresses_name_the_nodes_own_links() -> None:
    lab = json.loads(LAB.read_text())
    links = {(link["node"], link["iface"]) for link in lab["links"]}
    for node in lab["nodes"]:
        for iface in ran.addresses(node.get("env", {})):
            assert (node["name"], iface) in links, f"{node['name']}: no link {iface}"


def test_lab_addresses_agree_with_the_roles_defaults() -> None:
    """The lab sets the interface addresses; the roles' defaults say where the peers
    are. If one changes without the other, the nodes never find each other."""
    lab = {n["name"]: ran.addresses(n.get("env", {})) for n in json.loads(LAB.read_text())["nodes"]}

    def addr(node: str, iface: str) -> str:
        return lab[node][iface][0].split("/")[0]

    core = role("open5gs-core")["defaults"]
    gnb = role("ocudu-gnb")["defaults"]
    ue = role("srsue")["defaults"]
    assert core["N2_ADDR"] == gnb["AMF_ADDR"] == addr("core", "n2")
    assert core["N3_ADDR"] == addr("core", "n3")
    assert gnb["N2_ADDR"] == addr("gnb", "n2")
    assert gnb["N3_ADDR"] == addr("gnb", "n3")
    assert gnb["RADIO_ADDR"] == ue["GNB_RADIO_ADDR"] == addr("gnb", "radio")
    assert gnb["UE_RADIO_ADDR"] == ue["RADIO_ADDR"] == addr("ue", "radio")
    for key in ("UE_IMSI", "UE_K", "UE_OPC", "APN"):
        assert core[key] == ue[key], key
    assert core["MCC"] + core["MNC"] == gnb["PLMN"]
    assert core["TAC"] == gnb["TAC"]


def feed(pkg: str, lines: list[str]) -> list[tuple[str, str, dict[str, str]]]:
    t = ran.Tracker(ran.load_role(role(pkg)))
    out = []
    for line in lines:
        out += t.feed(line)
    return out


def test_core_stages_from_open5gs_output() -> None:
    got = feed(
        "open5gs-core",
        [
            "12/18 10:00:00.100: [sbi] INFO: [3a1e] NF registered [Heartbeat:10s]",
            "12/18 10:00:00.200: [amf] INFO: ngap_server() [10.53.1.2]:38412",
            "12/18 10:00:03.000: [amf] INFO: gNB-N2 accepted[10.53.1.1]:39102 in ng-path module",
            "12/18 10:00:03.001: [amf] INFO: gNB-N2 accepted[10.53.1.1] in master_sm module",
            "12/18 10:00:09.000: [gmm] INFO: [imsi-001010123456780] Registration complete",
        ],
    )
    assert got == [
        ("core-ready", "ok", {"ngap": "10.53.1.2"}),
        ("gnb-connected", "running", {}),
        ("gnb-connected", "ok", {"gnb": "10.53.1.1"}),
        ("ue-registered", "running", {}),
        ("ue-registered", "ok", {"imsi": "imsi-001010123456780"}),
    ]


def test_core_reports_the_gnb_leaving_and_coming_back() -> None:
    got = feed(
        "open5gs-core",
        [
            "[amf] INFO: ngap_server() [10.53.1.2]:38412",
            "[amf] INFO: gNB-N2 accepted[10.53.1.1] in master_sm module",
            "[amf] INFO: [Removed] Number of gNBs is now 0 (../src/amf/context.c:1305)",
            "[amf] INFO: gNB-N2 accepted[10.53.1.1] in master_sm module",
        ],
    )
    statuses = [(s, st) for s, st, _ in got if s == "gnb-connected"]
    assert statuses == [
        ("gnb-connected", "running"),
        ("gnb-connected", "ok"),
        ("gnb-connected", "failed"),
        ("gnb-connected", "ok"),
    ]


def test_gnb_stages_from_ocudu_output() -> None:
    got = feed(
        "ocudu-gnb",
        [
            "N2: Connection to AMF on 10.53.1.2:38412 completed",
            "==== gNB started ===",
        ],
    )
    assert got == [
        ("amf-connected", "ok", {"amf": "10.53.1.2:38412"}),
        ("cell-up", "running", {}),
        ("cell-up", "ok", {}),
    ]


def test_ue_stages_from_srsue_output() -> None:
    got = feed(
        "srsue",
        [
            "Attaching UE...",
            "Random Access Transmission: prach_occasion=0, preamble_index=0, ra-rnti=0x39, tti=174",
            "Random Access Complete.     c-rnti=0x4601, ta=0",
            "RRC Connected",
            "PDU Session Establishment successful. IP: 10.45.0.2",
            "RRC NR reconfiguration successful.",
        ],
    )
    assert got == [
        ("random-access", "ok", {"crnti": "0x4601"}),
        ("pdu-session", "running", {}),
        ("pdu-session", "ok", {"ip": "10.45.0.2"}),
    ]


def test_a_line_that_matches_nothing_changes_nothing() -> None:
    assert feed("ocudu-gnb", ["Cell pci=1, bw=10 MHz, 1T1R, dl_arfcn=368500 (n3)"]) == []


def test_ue_released_by_the_network_fails_its_session() -> None:
    assert feed("srsue", ["Attaching UE...", "Received RRC Release"]) == [
        ("pdu-session", "failed", {"line": "Received RRC Release"})
    ]


@pytest.mark.parametrize(
    ("line", "level"),
    [
        ("[amf] ERROR: Cannot find gNB", "error"),
        ("Failed to connect to AMF", "error"),
        ("[sbi] WARNING: Retry", "warn"),
        ("==== gNB started ===", "info"),
    ],
)
def test_levels(line: str, level: str) -> None:
    assert ran.level(line) == level


@pytest.mark.parametrize("pkg", PACKAGES)
def test_role_patterns_compile_and_name_their_groups(pkg: str) -> None:
    for rule in role(pkg)["stages"] + role(pkg).get("failures", []):
        re.compile(rule["pattern"])
    for t in ran.load_role(role(pkg)).templates:
        assert t[1].startswith("/run/ran/")


def test_colour_codes_are_stripped_before_matching() -> None:
    line = (
        "\x1b[32m12/18 06:30:46\x1b[0m: [\x1b[33mamf\x1b[0m] \x1b[1;32mINFO\x1b[0m: "
        "ngap_server() [10.53.1.2]:38412"
    )
    assert ran.ANSI.sub("", line) == "12/18 06:30:46: [amf] INFO: ngap_server() [10.53.1.2]:38412"


def test_programs_run_line_buffered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ran.shutil, "which", lambda name: "/usr/bin/stdbuf")
    assert ran.line_buffered(["gnb", "-c", "x"]) == ["stdbuf", "-oL", "-eL", "gnb", "-c", "x"]
    monkeypatch.setattr(ran.shutil, "which", lambda name: None)
    assert ran.line_buffered(["gnb"]) == ["gnb"]


def test_core_reports_a_ue_with_the_wrong_keys() -> None:
    """From a real run with a wrong OPc on the UE: the MAC check fails."""
    got = feed(
        "open5gs-core",
        [
            "[amf] INFO: ngap_server() [10.53.1.2]:38412",
            "[amf] INFO: gNB-N2 accepted[10.53.1.1] in master_sm module",
            "[amf] WARNING: [suci-0-001-01-0000-0-0-0123456780] Authentication reject",
            "[gmm] WARNING: Authentication failure(MAC failure)",
        ],
    )
    failed = [(s, d) for s, st, d in got if st == "failed"]
    assert [s for s, _ in failed] == ["ue-registered", "ue-registered"]
    assert failed[0][1]["rejected"] == "suci-0-001-01-0000-0-0-0123456780"

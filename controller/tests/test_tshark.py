"""Deep decode with tshark: real tshark for the decoding, a fake one for the
sandbox, timeout and argument checks."""

from __future__ import annotations

import os
import shutil
import struct
import sys
import time
from pathlib import Path

import pytest
from pcapgen import eth, ipv4
from ranlab_controller.capture import Packet, tshark
from ranlab_controller.capture.tshark import FilterError, TsharkError, TsharkMissing, decode

needs_tshark = pytest.mark.skipif(shutil.which("tshark") is None, reason="tshark not installed")


def ecpri_frame() -> bytes:
    # eCPRI rev 1, IQ data, payload 12: PC_ID 0x0102, SEQ_ID 7 (E bit set), 8 bytes IQ.
    body = bytes([0x10, 0x00]) + struct.pack("!H", 12) + struct.pack("!HBB", 0x0102, 7, 0x80)
    return eth(0xAEFE, body + b"\x11" * 8 + b"\0" * 20, vlans=((100, 7),))


def ptp_frame(kind: int = 0x0B, seq: int = 4242) -> bytes:
    msg = bytearray(64)  # an Announce message is 64 bytes
    msg[0], msg[1] = kind, 0x02  # messageType, versionPTP 2
    msg[2:4] = struct.pack("!H", 64)  # messageLength
    msg[4] = 24  # domainNumber
    msg[30:32] = struct.pack("!H", seq)  # sequenceId
    return eth(0x88F7, bytes(msg))


def frames(*datas: bytes) -> list[tuple[int, Packet]]:
    return [(i + 10, Packet(1_700_000_000_000_000_000 + i, "rlx", "in", d, len(d)))
            for i, d in enumerate(datas)]  # fmt: skip


@needs_tshark
def test_ecpri_and_ptp_field_by_field():
    out = decode(frames(ecpri_frame(), ptp_frame()))
    assert [f["index"] for f in out] == [10, 11]  # ring indices, not tshark's numbering
    ec, vlan = out[0]["layers"]["ecpri"], out[0]["layers"]["vlan"]
    assert (ec["ecpri_ecpri_revision"], ec["ecpri_ecpri_type"], ec["ecpri_ecpri_size"]) == (
        "1", "0", "12",
    )  # fmt: skip
    assert (vlan["vlan_vlan_id"], vlan["vlan_vlan_priority"]) == ("100", "7")
    ptp = out[1]["layers"]["ptp"]
    assert ptp["ptp_ptp_v2_messagetype"] == "11"  # Announce
    assert ptp["ptp_ptp_v2_domainnumber"] == "24"
    assert ptp["ptp_ptp_v2_sequenceid"] == "4242"
    assert "_ws_malformed" not in out[1]["layers"]  # a well-formed message


@needs_tshark
def test_display_filter_keeps_indices_and_cannot_widen_the_window():
    ping = eth(0x0800, ipv4(1, bytes([8, 0]) + b"\0" * 30))
    window = frames(ping, ptp_frame(), ping, ptp_frame(seq=1))
    assert [f["index"] for f in decode(window, "ptp")] == [11, 13]
    # The filter stands alone (never pasted into an expression of ours), so an attempt
    # to break out of parentheses is just a syntax error...
    with pytest.raises(FilterError, match="unexpected"):
        decode(window[:1], "1) || (1")
    # ...and a filter that matches everything still only sees the window it was given.
    assert [f["index"] for f in decode(window[:1], "frame")] == [10]


@needs_tshark
def test_an_invalid_filter_is_a_filter_error():
    with pytest.raises(FilterError):
        decode(frames(ptp_frame()), "ptp.nonsense_field == 3")
    with pytest.raises(FilterError, match="control"):
        decode(frames(ptp_frame()), "ptp\nmore")
    with pytest.raises(FilterError, match="256"):
        decode(frames(ptp_frame()), "x" * 300)


def fake_tshark(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "tshark"
    script.write_text(f"#!{sys.executable}\nimport json, os, sys, time\n{body}\n")
    script.chmod(0o755)
    return script


def test_runs_sandboxed_with_the_filter_as_one_argument(tmp_path, monkeypatch):
    # The fake prints one ek document describing how it was started.
    fake = fake_tshark(tmp_path, (
        "sys.stdin.buffer.read()\n"
        "doc = {'layers': {'frame': {'frame_frame_number': '1'}, 'argv': sys.argv[1:],"
        " 'env': dict(os.environ), 'cwd': os.getcwd()}}\n"
        "print(json.dumps({'index': {}}))\nprint(json.dumps(doc))"
    ))  # fmt: skip
    monkeypatch.setenv("RANLAB_TSHARK", str(fake))
    monkeypatch.setenv("SECRET_TOKEN", "should not leak")
    tricky = 'eth.src == 1 && "$(touch /tmp/pwned)" ; ls'
    (out,) = decode(frames(ptp_frame()), tricky)
    layers = out["layers"]
    assert layers["argv"] == ["-n", "-r", "-", "-T", "ek", "-Y", tricky]  # one argument
    env = layers["env"]
    assert "SECRET_TOKEN" not in env
    assert env["WIRESHARK_CONFIG_DIR"] == env["HOME"] == layers["cwd"]
    assert env["HOME"] != os.environ.get("HOME")
    assert not Path(env["HOME"]).exists()  # the temporary config dir was removed


def test_a_hanging_tshark_is_killed(tmp_path, monkeypatch):
    monkeypatch.setenv("RANLAB_TSHARK", str(fake_tshark(tmp_path, "time.sleep(60)")))
    t = time.monotonic()
    with pytest.raises(TsharkError, match="longer than"):
        decode(frames(ptp_frame()), timeout=0.5)
    assert time.monotonic() - t < 5


def test_failures_and_garbage_are_tshark_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("RANLAB_TSHARK", str(fake_tshark(tmp_path, "sys.exit(3)")))
    with pytest.raises(TsharkError, match="exited with 3"):
        decode(frames(ptp_frame()))
    monkeypatch.setenv("RANLAB_TSHARK", str(fake_tshark(tmp_path, "print('not json')")))
    with pytest.raises(TsharkError, match="isn't JSON"):
        decode(frames(ptp_frame()))
    fake = fake_tshark(
        tmp_path, "print(json.dumps({'layers': {'frame': {'frame_frame_number': '9'}}}))"
    )
    monkeypatch.setenv("RANLAB_TSHARK", str(fake))
    with pytest.raises(TsharkError, match="frame number"):
        decode(frames(ptp_frame()))


def test_missing_tshark(monkeypatch, tmp_path):
    monkeypatch.setenv("RANLAB_TSHARK", str(tmp_path / "nope"))
    with pytest.raises(TsharkMissing):
        decode(frames(ptp_frame()))


def test_as_root_tshark_runs_as_nobody_without_groups(monkeypatch):
    """The API image runs as root beside the Docker socket: a dissector bug must
    not inherit that. tshark gets uid/gid nobody and no supplementary groups, and
    its config directory is handed to nobody so it can start there."""
    seen: dict = {}
    chowned: list = []

    class Stop(Exception):
        pass

    def fake_popen(args, **kw):
        seen.update(kw)
        raise Stop

    monkeypatch.setattr(tshark.os, "geteuid", lambda: 0)
    monkeypatch.setattr(tshark.os, "chown", lambda p, u, g: chowned.append((p, u, g)))
    monkeypatch.setattr(tshark.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(tshark, "tshark_path", lambda: "/usr/bin/tshark")
    with pytest.raises(Stop):
        tshark.decode(frames(b"\x00" * 60))
    assert (seen["user"], seen["group"], seen["extra_groups"]) == (65534, 65534, [])
    assert chowned == [(seen["cwd"], 65534, 65534)]


def test_root_of_a_user_namespace_without_nobody_runs_tshark_as_itself(monkeypatch):
    """unshare --map-root-user: uid 0 inside, but 65534 isn't mapped, so chown and
    setuid to it fail with EINVAL. That root is an ordinary user outside."""
    seen: dict = {}

    def fake_popen(args, **kw):
        seen.update(kw)
        raise RuntimeError("stop")

    def unmapped(path, uid, gid):
        raise OSError(22, "Invalid argument", path)

    monkeypatch.setattr(tshark.os, "geteuid", lambda: 0)
    monkeypatch.setattr(tshark.os, "chown", unmapped)
    monkeypatch.setattr(tshark.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(tshark, "tshark_path", lambda: "/usr/bin/tshark")
    with pytest.raises(RuntimeError):
        tshark.decode(frames(b"\x00" * 60))
    assert not {"user", "group", "extra_groups"} & seen.keys()


def test_not_root_runs_tshark_as_itself(monkeypatch):
    seen: dict = {}

    def fake_popen(args, **kw):
        seen.update(kw)
        raise RuntimeError("stop")

    monkeypatch.setattr(tshark.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(tshark.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(tshark, "tshark_path", lambda: "/usr/bin/tshark")
    with pytest.raises(RuntimeError):
        tshark.decode(frames(b"\x00" * 60))
    assert not {"user", "group", "extra_groups"} & seen.keys()

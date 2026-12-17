"""scripts/check-version.py: a release tag must match the versions in the source."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_version", ROOT / "scripts/check-version.py")
check_version = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_version)


def test_semver_and_pep440_spellings():
    assert check_version.expected("v1.2.3") == ("1.2.3", "1.2.3")
    assert check_version.expected("0.5.0-rc.2") == ("0.5.0-rc.2", "0.5.0rc2")
    assert check_version.expected("v1.0.0-alpha.1") == ("1.0.0-alpha.1", "1.0.0a1")
    for bad in ("v1.2", "1.2.3.4", "v1.2.3-dev", "v1.2.3rc1", "latest"):
        with pytest.raises(SystemExit):
            check_version.expected(bad)


def tree(tmp_path: Path, py: str, web: str) -> Path:
    (tmp_path / "controller/src/ranlab_controller").mkdir(parents=True)
    (tmp_path / "web").mkdir()
    (tmp_path / "controller/pyproject.toml").write_text(
        f'[project]\nname = "x"\nversion = "{py}"\n'
    )
    (tmp_path / "controller/src/ranlab_controller/__init__.py").write_text(
        f'__version__ = "{py}"\n'
    )
    (tmp_path / "web/package.json").write_text(json.dumps({"version": web}))
    return tmp_path


def test_every_place_must_agree(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(check_version, "ROOT", tree(tmp_path, "0.5.0rc1", "0.5.0-rc.1"))
    assert check_version.main(["x", "v0.5.0-rc.1"]) == 0
    assert check_version.main(["x", "v0.5.0"]) == 1
    err = capsys.readouterr().err
    assert "controller/pyproject.toml: 0.5.0rc1 (expected 0.5.0)" in err
    assert "web/package.json: 0.5.0-rc.1 (expected 0.5.0)" in err


def test_one_place_behind_is_caught(tmp_path, monkeypatch, capsys):
    root = tree(tmp_path, "0.5.0", "0.5.0")
    (root / "controller/src/ranlab_controller/__init__.py").write_text('__version__ = "0.4.0"\n')
    monkeypatch.setattr(check_version, "ROOT", root)
    assert check_version.main(["x", "v0.5.0"]) == 1
    assert "__init__.py: 0.4.0 (expected 0.5.0)" in capsys.readouterr().err

"""The unit template and the deploy scripts (no systemd, no sudo, no network)."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_UNIT = _REPO_ROOT / "etc" / "systemd" / "conveyor.service"
_SETUP = _REPO_ROOT / "scripts" / "setup-service"


def _dry_run(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    base = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "CONF_DIR": str(tmp_path / "conf"),
        "SCRATCH_DIR": str(tmp_path / "scratch"),
    }
    return subprocess.run(
        [str(_SETUP), "--dry-run"],
        env={**base, **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_dry_run_creates_nothing(tmp_path: Path) -> None:
    result = _dry_run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "conf").exists()
    assert not (tmp_path / "scratch").exists()


def test_a_dry_run_renders_every_placeholder(tmp_path: Path) -> None:
    result = _dry_run(tmp_path, CONVEYOR_PORT="8123")
    assert result.returncode == 0, result.stderr
    assert "@@" not in result.stdout
    assert "--bind 127.0.0.1:8123 " in result.stdout
    assert f"EnvironmentFile={tmp_path}/conf/conveyor.env" in result.stdout


def test_an_unsafe_path_is_refused(tmp_path: Path) -> None:
    result = _dry_run(tmp_path, CONF_DIR=str(tmp_path / "a b"))
    assert result.returncode == 1
    assert "cannot be put in a unit file safely" in result.stderr


@pytest.mark.parametrize("fqdn", ["bad host", "x;y", "-bad"])
def test_a_bad_fqdn_is_refused(tmp_path: Path, fqdn: str) -> None:
    result = _dry_run(tmp_path, CONVEYOR_FQDN=fqdn)
    assert result.returncode == 1
    assert "is not a host name" in result.stderr


def test_a_bad_port_is_refused(tmp_path: Path) -> None:
    result = _dry_run(tmp_path, CONVEYOR_PORT="80;x")
    assert result.returncode == 1
    assert "is not a port number" in result.stderr


def test_the_unit_binds_loopback_only() -> None:
    text = _UNIT.read_text()
    assert "--bind 127.0.0.1:@@PORT@@" in text
    assert "0.0.0.0" not in text


def test_the_unit_hardens_what_conveyor_does_not_need() -> None:
    text = _UNIT.read_text()
    for line in ("NoNewPrivileges=true", "PrivateTmp=true", "ProtectSystem=full"):
        assert line in text


def test_the_unit_uses_only_placeholders_the_script_fills() -> None:
    placeholders = set(re.findall(r"@@[A-Z_]+@@", _UNIT.read_text()))
    script = _SETUP.read_text()
    assert placeholders
    for placeholder in placeholders:
        assert f"s|{placeholder}|" in script, placeholder


def test_the_env_file_is_never_sourced_by_on_deploy() -> None:
    lines = [
        line
        for line in (_REPO_ROOT / "scripts" / "on-deploy").read_text().splitlines()
        if not line.lstrip().startswith("#")
    ]
    assert not [line for line in lines if re.match(r"\s*(source|\.)\s", line)]
    assert any("--env-file" in line for line in lines)

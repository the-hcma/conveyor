"""A credential directory that the user cannot read: sudo is asked, never assumed empty."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.fake_sudo import env_with_fake_sudo
from tests.test_credentials_deploy import _with_credentials
from tests.test_deploy_files import _SETUP


def _private_dir_run(tmp_path: Path, *flags: str, answer: str) -> subprocess.CompletedProcess[str]:
    cred = _with_credentials(tmp_path, "secret-key", "webhook-secret")
    cred.chmod(0o000)
    try:
        env, _, _ = env_with_fake_sudo(tmp_path)
        return subprocess.run(
            [str(_SETUP), *flags],
            env={**env, "FAKE_SUDO_ANSWER": answer},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        cred.chmod(0o755)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can look inside a mode 000 directory")
@pytest.mark.parametrize("flags", [("--dry-run",), ()])
def test_a_private_credential_directory_is_asked_with_sudo_not_assumed_empty(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    result = _private_dir_run(tmp_path, *flags, answer="present")
    assert result.returncode == 0, result.stderr
    assert "would encrypt the secret-key" not in result.stdout
    sudo_log = tmp_path / "sudo.log"
    assert not sudo_log.exists() or "systemd-creds encrypt" not in sudo_log.read_text()
    if flags:
        assert "LoadCredentialEncrypted=webhook-secret" in result.stdout
        assert "systemctl enable conveyor.service" in result.stdout
    else:
        assert "conveyor.service restarted" in result.stdout


@pytest.mark.skipif(os.geteuid() == 0, reason="root can look inside a mode 000 directory")
@pytest.mark.parametrize("flags", [("--dry-run",), ()])
def test_a_sudo_that_fails_on_a_private_directory_is_an_error_not_a_missing_file(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    result = _private_dir_run(tmp_path, *flags, answer="")
    assert result.returncode == 1
    assert "cannot tell whether" in result.stderr
    assert "would encrypt" not in result.stdout


@pytest.mark.skipif(os.geteuid() == 0, reason="root can enter any directory")
def test_a_credential_directory_under_a_parent_that_cannot_be_entered_is_asked_with_sudo(
    tmp_path: Path,
) -> None:
    parent = tmp_path / "locked"
    parent.mkdir()
    cred = parent / "cred"
    cred.mkdir()
    (cred / "webhook-secret.cred").write_text("blob")
    parent.chmod(0o000)
    try:
        env, _, _ = env_with_fake_sudo(tmp_path)
        absent = subprocess.run(
            [str(_SETUP), "--dry-run"],
            env={**env, "CRED_DIR": str(cred), "FAKE_SUDO_ANSWER": ""},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        present = subprocess.run(
            [str(_SETUP), "--dry-run"],
            env={**env, "CRED_DIR": str(cred), "FAKE_SUDO_ANSWER": "present"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        parent.chmod(0o755)
    # An unenterable parent is not "no credentials": sudo is asked and its failure is an error.
    assert absent.returncode == 1
    assert "cannot tell whether" in absent.stderr
    assert present.returncode == 0, present.stderr
    assert "would encrypt the secret-key" not in present.stdout


@pytest.mark.skipif(os.geteuid() == 0, reason="root can look inside a mode 000 directory")
def test_an_absent_answer_on_a_private_directory_means_the_credential_is_missing(
    tmp_path: Path,
) -> None:
    result = _private_dir_run(tmp_path, "--dry-run", answer="absent")
    assert result.returncode == 0, result.stderr
    assert "would encrypt the secret-key" in result.stdout

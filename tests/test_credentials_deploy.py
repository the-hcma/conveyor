"""Credentials for the two secrets: the unit, setup-service --set-credential and on-deploy."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.test_deploy_files import _REPO_ROOT, _SETUP, _dry_run, _fake_uv


def _with_credentials(tmp_path: Path, *names: str) -> Path:
    cred = tmp_path / "cred"
    cred.mkdir()
    for name in names:
        (cred / f"{name}.cred").write_text("encrypted-blob")
    return cred


def test_the_unit_loads_the_secrets_as_encrypted_credentials_that_exist(tmp_path: Path) -> None:
    cred = _with_credentials(tmp_path, "secret-key", "webhook-secret")
    out = _dry_run(tmp_path).stdout
    assert f"LoadCredentialEncrypted=secret-key:{cred}/secret-key.cred" in out
    assert f"LoadCredentialEncrypted=webhook-secret:{cred}/webhook-secret.cred" in out
    assert "@@" not in out


def test_a_missing_credential_is_not_loaded_because_systemd_would_refuse_to_start(
    tmp_path: Path,
) -> None:
    _with_credentials(tmp_path, "secret-key")
    out = _dry_run(tmp_path).stdout
    assert "LoadCredentialEncrypted=secret-key:" in out
    assert "LoadCredentialEncrypted=webhook-secret:" not in out


def test_a_webhook_credential_counts_as_the_secret_without_any_env_value(tmp_path: Path) -> None:
    _with_credentials(tmp_path, "secret-key", "webhook-secret")
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "conveyor.env").write_text("CONVEYOR_ALLOWED_HOSTS=conveyor.hcma.info\n")
    out = _dry_run(tmp_path).stdout
    assert "systemctl enable conveyor.service" in out
    assert "NOT enabled" not in out


def test_a_dry_run_says_it_would_make_the_secret_key_credential(tmp_path: Path) -> None:
    out = _dry_run(tmp_path).stdout
    assert "would encrypt the secret-key credential" in out
    assert "systemd-creds encrypt --name=secret-key" in out


def _fake_sudo(tmp_path: Path) -> tuple[Path, Path]:
    """A `sudo` that records its arguments and the first line of its input, and changes nothing."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "sudo.log"
    sudo = bin_dir / "sudo"
    sudo.write_text(
        "#!/usr/bin/env bash\n"
        'echo "ARGS $*" >>"$FAKE_SUDO_LOG"\n'
        "if [[ ! -t 0 ]]; then\n"
        "  IFS= read -r line || true\n"
        '  echo "STDIN ${#line}" >>"$FAKE_SUDO_LOG"\n'
        "fi\n"
    )
    sudo.chmod(0o755)
    (bin_dir / "uv").write_text("#!/usr/bin/env bash\nexit 0\n")
    (bin_dir / "uv").chmod(0o755)
    return bin_dir, log


def test_a_real_first_run_writes_an_env_file_without_secrets_and_pipes_the_key_to_sudo(
    tmp_path: Path,
) -> None:
    bin_dir, log = _fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP)],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "CONF_DIR": str(tmp_path / "conf"),
            "CRED_DIR": str(tmp_path / "cred"),
            "SCRATCH_DIR": str(tmp_path / "scratch"),
            "CONVEYOR_PRIVATE_TMP_DIRS": "/nonexistent-private-tmp",
            "FAKE_SUDO_LOG": str(log),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    env_file = tmp_path / "conf" / "conveyor.env"
    text = env_file.read_text()
    assert "CONVEYOR_SECRET_KEY=" not in text
    assert "CONVEYOR_WEBHOOK_SECRET=" not in text
    assert oct(env_file.stat().st_mode & 0o777) == "0o600"
    calls = log.read_text()
    assert "systemd-creds encrypt --name=secret-key - " in calls
    stdin_lengths = [int(n) for n in re.findall(r"STDIN (\d+)", calls)]
    assert stdin_lengths and max(stdin_lengths) >= 60
    assert "NOT enabled and NOT started" in result.stdout


def test_an_existing_secret_key_credential_is_not_regenerated(tmp_path: Path) -> None:
    _with_credentials(tmp_path, "secret-key")
    assert "would encrypt the secret-key" not in _dry_run(tmp_path).stdout


def test_secrets_still_in_an_older_env_file_are_reported(tmp_path: Path) -> None:
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "conveyor.env").write_text(
        "CONVEYOR_ALLOWED_HOSTS=conveyor.hcma.info\nCONVEYOR_SECRET_KEY=k\nCONVEYOR_WEBHOOK_SECRET=w\n"
    )
    out = _dry_run(tmp_path).stdout
    assert "still holds CONVEYOR_SECRET_KEY" in out
    assert "still holds CONVEYOR_WEBHOOK_SECRET" in out
    assert "systemctl enable conveyor.service" in out


def _set_credential(
    tmp_path: Path, *args: str, stdin: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(_SETUP), *args],
        input=stdin,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "CONF_DIR": str(tmp_path / "conf"),
            "CRED_DIR": str(tmp_path / "cred"),
            "SCRATCH_DIR": str(tmp_path / "scratch"),
            "CONVEYOR_PRIVATE_TMP_DIRS": "/nonexistent-private-tmp",
        },
        capture_output=True,
        text=True,
        check=False,
    )


def test_set_credential_dry_run_reads_nothing_and_changes_nothing(tmp_path: Path) -> None:
    result = _set_credential(tmp_path, "--dry-run", "--set-credential", "webhook-secret")
    assert result.returncode == 0, result.stderr
    assert "would encrypt the webhook-secret credential" in result.stdout
    assert not (tmp_path / "cred").exists()


@pytest.mark.parametrize("name", ["", "other", "../secret-key", "webhook-secret.cred"])
def test_set_credential_refuses_an_unknown_name(tmp_path: Path, name: str) -> None:
    result = _set_credential(tmp_path, "--set-credential", name, stdin="x\n")
    assert result.returncode == 2
    assert "unknown credential" in result.stderr


def test_set_credential_needs_a_name(tmp_path: Path) -> None:
    assert _set_credential(tmp_path, "--set-credential").returncode == 2


def test_set_credential_refuses_an_empty_value_before_touching_sudo(tmp_path: Path) -> None:
    result = _set_credential(tmp_path, "--set-credential", "webhook-secret", stdin="\n")
    assert result.returncode == 1
    assert "the value is empty" in result.stderr


def test_the_secret_value_is_never_an_argument_in_setup_service() -> None:
    text = _SETUP.read_text()
    assert "systemd-creds encrypt" in text
    assert "printf '%s' \"${value}\" | sudo systemd-creds encrypt" in text


def test_on_deploy_gives_the_checks_a_throwaway_secret_when_the_env_file_has_none(
    tmp_path: Path,
) -> None:
    conf = tmp_path / "conf"
    conf.mkdir()
    env_file = conf / "conveyor.env"
    env_file.write_text("CONVEYOR_ALLOWED_HOSTS=conveyor.hcma.info\n")
    bin_dir, log = _fake_uv(tmp_path)
    result = subprocess.run(
        [str(_REPO_ROOT / "scripts" / "on-deploy")],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "CONVEYOR_ENV_FILE": str(env_file),
            "FAKE_UV_LOG": str(log),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "k=on-deploy-only-not-the-service-key" in log.read_text()

"""Credentials for the two secrets: the unit, setup-service --set-credential and on-deploy."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.fake_sudo import env_with_fake_sudo
from tests.test_deploy_files import _SETUP, _dry_run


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
    assert "systemd-creds encrypt --with-key=host --name=secret-key" in out
    # The unit that a real run would install loads the credential it would have just made.
    assert f"LoadCredentialEncrypted=secret-key:{tmp_path}/cred/secret-key.cred" in out


def test_a_real_first_run_writes_an_env_file_without_secrets_and_pipes_the_key_to_sudo(
    tmp_path: Path,
) -> None:
    env, log, piped = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP)],
        env=env,
        stdin=subprocess.DEVNULL,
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
    assert "systemd-creds encrypt --with-key=host --name=secret-key - " in log.read_text()
    # The generated key arrives on stdin (about 67 characters), never in an argument.
    key = piped.read_text()
    assert len(key) >= 60
    assert key not in log.read_text()
    assert "NOT enabled and NOT started" in result.stdout


def test_set_credential_pipes_the_value_to_systemd_creds_and_installs_it_atomically(
    tmp_path: Path,
) -> None:
    env, log, piped = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP), "--set-credential", "webhook-secret"],
        env=env,
        input="  a webhook secret with edge spaces  \n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    dest = f"{tmp_path}/cred/webhook-secret.cred"
    calls = log.read_text().splitlines()
    assert f"ARGS install -d -m 755 {tmp_path}/cred" in calls
    assert f"ARGS systemd-creds encrypt --with-key=host --name=webhook-secret - {dest}.new" in calls
    assert f"ARGS chmod 600 {dest}.new" in calls
    assert f"ARGS mv -f {dest}.new {dest}" in calls
    chmod_at = calls.index(f"ARGS chmod 600 {dest}.new")
    assert chmod_at < calls.index(f"ARGS mv -f {dest}.new {dest}")
    # Edge whitespace is kept; the value is on stdin only, not in an argument or the output.
    assert piped.read_text() == "  a webhook secret with edge spaces  "
    assert "edge spaces" not in log.read_text()
    assert "edge spaces" not in result.stdout + result.stderr
    assert "run scripts/setup-service again" in result.stdout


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
            "UNIT_DIR": str(tmp_path / "units"),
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
    env, log, _ = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP), "--set-credential", "webhook-secret"],
        env=env,
        input="\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "the value is empty" in result.stderr
    assert not log.exists()


def test_the_secret_value_is_never_an_argument_in_setup_service() -> None:
    text = _SETUP.read_text()
    assert "systemd-creds encrypt" in text
    assert "printf '%s' \"${value}\" | sudo systemd-creds encrypt" in text


@pytest.mark.parametrize("line", ["\r\n", "\r\r\n", "\r", "\n"])
def test_set_credential_rejects_a_blank_line_ending_before_sudo(tmp_path: Path, line: str) -> None:
    env, log, _ = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP), "--set-credential", "webhook-secret"],
        env=env,
        input=line,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "the value is empty" in result.stderr
    assert not log.exists()


def test_set_credential_strips_a_crlf_line_ending_and_nothing_else(tmp_path: Path) -> None:
    env, _, piped = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP), "--set-credential", "webhook-secret"],
        env=env,
        input=" secret \r\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert piped.read_text() == " secret "


def test_an_existing_credential_directory_keeps_its_mode(tmp_path: Path) -> None:
    env, log, _ = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP), "--set-credential", "webhook-secret"],
        env={**env, "FAKE_SUDO_TEST_RESULT": "0"},
        input="value\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "install -d" not in log.read_text()


def test_the_real_credentials_are_checked_before_the_running_service_is_touched(
    tmp_path: Path,
) -> None:
    _with_credentials(tmp_path, "secret-key", "webhook-secret")
    out = _dry_run(tmp_path).stdout
    assert out.index("scripts/on-deploy") < out.index("scripts/manage check")
    assert out.index("scripts/manage check") < out.index("would install this unit")
    assert out.index("scripts/manage check") < out.index("systemctl restart")


def test_replacing_a_credential_keeps_the_previous_one_under_its_own_name(tmp_path: Path) -> None:
    _with_credentials(tmp_path, "webhook-secret")
    env, log, _ = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP), "--set-credential", "webhook-secret"],
        env=env,
        input="value\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    dest = f"{tmp_path}/cred/webhook-secret.cred"
    calls = log.read_text().splitlines()
    (kept,) = [c for c in calls if c.startswith(f"ARGS cp -p {dest} {dest}.prev-")]
    assert re.fullmatch(rf"ARGS cp -p {re.escape(dest)} {re.escape(dest)}\.prev-\d{{14}}", kept)
    assert calls.index(kept) < calls.index(f"ARGS mv -f {dest}.new {dest}")
    assert ".prev-<time>" in result.stdout


def test_a_first_credential_has_nothing_to_keep(tmp_path: Path) -> None:
    env, log, _ = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP), "--set-credential", "webhook-secret"],
        env=env,
        input="value\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert ".prev" not in log.read_text()


def test_the_insecure_development_key_is_refused_before_sudo(tmp_path: Path) -> None:
    env, log, _ = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP), "--set-credential", "secret-key"],
        env=env,
        input="django-insecure-local-dev-only\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "insecure development key" in result.stderr
    assert not log.exists()

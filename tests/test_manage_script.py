"""scripts/manage: manage.py with the service's env file and credentials (no systemd, no sudo)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.fake_sudo import env_with_fake_sudo
from tests.test_credentials_deploy import _with_credentials
from tests.test_deploy_files import _REPO_ROOT

_MANAGE = _REPO_ROOT / "scripts" / "manage"


def _manage(tmp_path: Path, *args: str) -> tuple[int, list[str], str]:
    env, log, _ = env_with_fake_sudo(tmp_path)
    conf = tmp_path / "conf"
    conf.mkdir(exist_ok=True)
    (conf / "conveyor.env").write_text("CONVEYOR_ALLOWED_HOSTS=x\n")
    result = subprocess.run(
        [str(_MANAGE), *args],
        env={
            **env,
            "CONVEYOR_ENV_FILE": str(conf / "conveyor.env"),
            "FAKE_SUDO_ANSWER": "absent",
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return result.returncode, calls, result.stderr


def test_manage_runs_the_command_in_a_transient_unit_with_the_credentials(tmp_path: Path) -> None:
    cred = _with_credentials(tmp_path, "secret-key", "webhook-secret")
    code, calls, err = _manage(tmp_path, "prune_webhooks", "--days", "3")
    assert code == 0, err
    (call,) = calls
    assert call.startswith("ARGS systemd-run --quiet --pipe --wait --collect ")
    assert f"--property=LoadCredentialEncrypted=secret-key:{cred}/secret-key.cred" in call
    assert f"--property=LoadCredentialEncrypted=webhook-secret:{cred}/webhook-secret.cred" in call
    assert f"--property=EnvironmentFile={tmp_path}/conf/conveyor.env" in call
    assert call.endswith("/.venv/bin/python manage.py prune_webhooks --days 3")


def test_manage_loads_only_the_credentials_that_exist(tmp_path: Path) -> None:
    _with_credentials(tmp_path, "secret-key")
    code, calls, err = _manage(tmp_path, "check")
    assert code == 0, err
    assert "LoadCredentialEncrypted=secret-key:" in calls[0]
    assert "LoadCredentialEncrypted=webhook-secret:" not in calls[0]


def test_manage_without_an_env_file_says_to_run_setup_first(tmp_path: Path) -> None:
    env, log, _ = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_MANAGE), "check"],
        env={**env, "CONVEYOR_ENV_FILE": str(tmp_path / "missing.env")},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "run scripts/setup-service first" in result.stderr
    assert not log.exists()


def test_manage_refuses_when_sudo_cannot_look_inside_a_private_directory(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root can look inside a mode 000 directory")
    cred = _with_credentials(tmp_path, "secret-key")
    cred.chmod(0o000)
    try:
        env, log, _ = env_with_fake_sudo(tmp_path)
        conf = tmp_path / "conf"
        conf.mkdir()
        (conf / "conveyor.env").write_text("X=1\n")
        result = subprocess.run(
            [str(_MANAGE), "check"],
            env={**env, "CONVEYOR_ENV_FILE": str(conf / "conveyor.env")},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        cred.chmod(0o755)
    assert result.returncode == 1
    assert "cannot tell whether" in result.stderr
    assert not log.exists()


def test_manage_keeps_a_literal_dollar_sign_from_systemd_expansion(tmp_path: Path) -> None:
    code, calls, err = _manage(tmp_path, "shell", "-c", 'print("${HOME}", "$x", 5)')
    assert code == 0, err
    assert calls[0].endswith('manage.py shell -c print("$${HOME}", "$$x", 5)')


def test_manage_without_a_credential_directory_loads_none_and_does_not_ask_sudo(
    tmp_path: Path,
) -> None:
    code, calls, err = _manage(tmp_path, "check")
    assert code == 0, err
    assert "LoadCredentialEncrypted" not in calls[0]


def test_manage_refuses_to_omit_a_credential_that_the_installed_unit_loads(tmp_path: Path) -> None:
    units = tmp_path / "units"
    units.mkdir()
    (units / "conveyor.service").write_text(
        f"[Service]\nLoadCredentialEncrypted=secret-key:{tmp_path}/cred/secret-key.cred\n"
    )
    code, calls, err = _manage(tmp_path, "check")
    assert code == 1
    assert "loads secret-key but" in err
    assert calls == []

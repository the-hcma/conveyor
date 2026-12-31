"""First provisioning of the secret key and an installed unit (no systemd, no sudo)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.fake_sudo import env_with_fake_sudo
from tests.test_deploy_files import _SETUP


def _first_run(tmp_path: Path, **extra: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    env, log, _ = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP)],
        env={**env, **extra},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return result, log


def test_a_failing_key_generator_stops_setup_and_stores_nothing(tmp_path: Path) -> None:
    fake = tmp_path / "failbin"
    fake.mkdir()
    (fake / "python3").write_text("#!/usr/bin/env bash\nexit 1\n")
    (fake / "python3").chmod(0o755)
    env, _, _ = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP)],
        env={**env, "PATH": f"{fake}:{env['PATH']}"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "could not generate a secret key" in result.stderr
    sudo_log = Path(env["FAKE_SUDO_LOG"])
    assert not sudo_log.exists() or "systemd-creds encrypt" not in sudo_log.read_text()


def test_a_generator_printing_nothing_is_not_stored_either(tmp_path: Path) -> None:
    fake = tmp_path / "emptybin"
    fake.mkdir()
    (fake / "python3").write_text("#!/usr/bin/env bash\nexit 0\n")
    (fake / "python3").chmod(0o755)
    env, log, _ = env_with_fake_sudo(tmp_path)
    result = subprocess.run(
        [str(_SETUP)],
        env={**env, "PATH": f"{fake}:{env['PATH']}"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "could not generate a secret key" in result.stderr
    assert not log.exists() or "systemd-creds encrypt" not in log.read_text()


def _install_unit(tmp_path: Path, text: str) -> None:
    units = tmp_path / "units"
    units.mkdir()
    (units / "conveyor.service").write_text(text)


def test_a_missing_key_credential_of_an_installed_unit_is_an_error_not_a_new_key(
    tmp_path: Path,
) -> None:
    _install_unit(
        tmp_path, f"[Service]\nLoadCredentialEncrypted=secret-key:{tmp_path}/cred/secret-key.cred\n"
    )
    result, log = _first_run(tmp_path)
    assert result.returncode == 1
    assert "loads secret-key but" in result.stderr
    assert "is missing" in result.stderr
    assert not log.exists() or "systemd-creds encrypt" not in log.read_text()


def test_a_lost_key_credential_is_an_error_even_when_an_old_env_file_still_has_a_key(
    tmp_path: Path,
) -> None:
    _install_unit(
        tmp_path,
        f"[Service]\nLoadCredentialEncrypted=secret-key:{tmp_path}/cred/secret-key.cred\n",
    )
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "conveyor.env").write_text("CONVEYOR_SECRET_KEY=legacy\nCONVEYOR_WEBHOOK_SECRET=w\n")
    result, log = _first_run(tmp_path)
    assert result.returncode == 1
    assert "loads secret-key but" in result.stderr
    assert not log.exists()


def test_an_installed_unit_that_never_loaded_a_key_keeps_an_env_file_key(tmp_path: Path) -> None:
    _install_unit(tmp_path, "[Service]\nEnvironmentFile=/x\n")
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "conveyor.env").write_text("CONVEYOR_SECRET_KEY=legacy\nCONVEYOR_WEBHOOK_SECRET=w\n")
    result, log = _first_run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "systemd-creds encrypt" not in log.read_text()


def test_an_installed_unit_that_never_loaded_a_key_may_get_one(tmp_path: Path) -> None:
    _install_unit(tmp_path, "[Service]\nEnvironmentFile=/x\n")
    result, log = _first_run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "systemd-creds encrypt --with-key=host --name=secret-key" in log.read_text()


def test_a_lost_webhook_credential_of_an_installed_unit_is_an_error_not_a_fallback(
    tmp_path: Path,
) -> None:
    _install_unit(
        tmp_path,
        f"[Service]\nLoadCredentialEncrypted=webhook-secret:{tmp_path}/cred/webhook-secret.cred\n",
    )
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "conveyor.env").write_text("CONVEYOR_WEBHOOK_SECRET=stale\n")
    result, log = _first_run(tmp_path)
    assert result.returncode == 1
    assert "loads webhook-secret but" in result.stderr
    assert not log.exists()

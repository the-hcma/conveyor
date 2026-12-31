"""Credentials for the two secrets: the unit, setup-service --set-credential and on-deploy."""

from __future__ import annotations

import os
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
    assert "systemd-creds encrypt --with-key=host --name=secret-key" in out
    # The unit that a real run would install loads the credential it would have just made.
    assert f"LoadCredentialEncrypted=secret-key:{tmp_path}/cred/secret-key.cred" in out


def _fake_sudo(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A `sudo` that logs its arguments, keeps what systemd-creds is piped, changes nothing."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "sudo.log"
    piped = tmp_path / "sudo.stdin"
    sudo = bin_dir / "sudo"
    sudo.write_text(
        "#!/usr/bin/env bash\n"
        '[[ "${1:-}" == -n ]] && shift\n'
        'if [[ "${1:-}" == sh ]]; then\n'
        '  [[ -n "${FAKE_SUDO_ANSWER:-}" ]] || exit 1\n'
        '  echo "${FAKE_SUDO_ANSWER}"\n'
        "  exit 0\n"
        "fi\n"
        'echo "ARGS $*" >>"$FAKE_SUDO_LOG"\n'
        'if [[ "$*" == *systemd-creds* ]]; then\n'
        '  cat >>"$FAKE_SUDO_STDIN"\n'
        "elif [[ ! -t 0 ]]; then\n"
        "  cat >/dev/null  # drain a pipe so that the writer never gets SIGPIPE\n"
        "fi\n"
    )
    sudo.chmod(0o755)
    (bin_dir / "uv").write_text("#!/usr/bin/env bash\nexit 0\n")
    (bin_dir / "uv").chmod(0o755)
    return bin_dir, log, piped


def _env_with_fake_sudo(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    bin_dir, log, piped = _fake_sudo(tmp_path)
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "CONF_DIR": str(tmp_path / "conf"),
        "CRED_DIR": str(tmp_path / "cred"),
        "UNIT_DIR": str(tmp_path / "units"),
        "SCRATCH_DIR": str(tmp_path / "scratch"),
        "CONVEYOR_PRIVATE_TMP_DIRS": "/nonexistent-private-tmp",
        "FAKE_SUDO_LOG": str(log),
        "FAKE_SUDO_STDIN": str(piped),
    }
    return env, log, piped


def test_a_real_first_run_writes_an_env_file_without_secrets_and_pipes_the_key_to_sudo(
    tmp_path: Path,
) -> None:
    env, log, piped = _env_with_fake_sudo(tmp_path)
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
    env, log, piped = _env_with_fake_sudo(tmp_path)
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
    env, log, _ = _env_with_fake_sudo(tmp_path)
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


def test_on_deploy_gives_the_checks_a_throwaway_secret_when_the_env_file_has_none(
    tmp_path: Path,
) -> None:
    conf = tmp_path / "conf"
    conf.mkdir()
    env_file = conf / "conveyor.env"
    env_file.write_text("CONVEYOR_ALLOWED_HOSTS=conveyor.hcma.info\nCONVEYOR_WEBHOOK_SECRET=\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "uv.log"
    uv = bin_dir / "uv"
    uv.write_text(
        "#!/usr/bin/env bash\n"
        'echo "$* k=${CONVEYOR_SECRET_KEY:-unset} w=${CONVEYOR_WEBHOOK_SECRET:-unset}"'
        ' >>"$FAKE_UV_LOG"\n'
    )
    uv.chmod(0o755)
    result = subprocess.run(
        [str(_REPO_ROOT / "scripts" / "on-deploy")],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "CONVEYOR_ENV_FILE": str(env_file),
            "FAKE_UV_LOG": str(log),
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calls = log.read_text().splitlines()
    assert calls
    for call in calls:
        assert "k=on-deploy-only-not-the-service-key" in call
        assert "w=on-deploy-only-not-the-webhook-secret" in call


def test_an_env_file_secret_is_not_replaced_by_the_throwaway(tmp_path: Path) -> None:
    env_file = _with_env_secrets(tmp_path)
    bin_dir, log = _fake_uv(tmp_path)
    result = subprocess.run(
        [str(_REPO_ROOT / "scripts" / "on-deploy")],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "CONVEYOR_ENV_FILE": str(env_file),
            "FAKE_UV_LOG": str(log),
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert all(c.endswith("k=real-key") for c in log.read_text().splitlines())


def _with_env_secrets(tmp_path: Path) -> Path:
    conf = tmp_path / "conf"
    conf.mkdir()
    env_file = conf / "conveyor.env"
    env_file.write_text("CONVEYOR_SECRET_KEY=real-key\nCONVEYOR_WEBHOOK_SECRET=real-hook\n")
    return env_file


@pytest.mark.parametrize("line", ["\r\n", "\r\r\n", "\r", "\n"])
def test_set_credential_rejects_a_blank_line_ending_before_sudo(tmp_path: Path, line: str) -> None:
    env, log, _ = _env_with_fake_sudo(tmp_path)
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
    env, _, piped = _env_with_fake_sudo(tmp_path)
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


def _first_run(tmp_path: Path, **extra: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    env, log, _ = _env_with_fake_sudo(tmp_path)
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
    env, _, _ = _env_with_fake_sudo(tmp_path)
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
    env, log, _ = _env_with_fake_sudo(tmp_path)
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


def _private_dir_run(tmp_path: Path, *flags: str, answer: str) -> subprocess.CompletedProcess[str]:
    cred = _with_credentials(tmp_path, "secret-key", "webhook-secret")
    cred.chmod(0o000)
    try:
        env, _, _ = _env_with_fake_sudo(tmp_path)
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
        env, _, _ = _env_with_fake_sudo(tmp_path)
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

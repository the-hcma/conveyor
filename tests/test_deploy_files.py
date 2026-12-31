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
        "CRED_DIR": str(tmp_path / "cred"),
        "SCRATCH_DIR": str(tmp_path / "scratch"),
        # tmp_path is under /tmp on Linux, which the real default refuses as a state directory.
        "CONVEYOR_PRIVATE_TMP_DIRS": "/nonexistent-private-tmp",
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


@pytest.mark.parametrize("port", ["80", "99999", "1023", "65536"])
def test_a_port_outside_1024_to_65535_is_refused(tmp_path: Path, port: str) -> None:
    result = _dry_run(tmp_path, CONVEYOR_PORT=port)
    assert result.returncode == 1
    assert "is not a port number" in result.stderr


def test_a_dry_run_without_a_webhook_secret_says_the_unit_would_not_start(tmp_path: Path) -> None:
    result = _dry_run(tmp_path)
    assert "NOT started" in result.stdout
    assert "systemctl restart" not in result.stdout
    assert "on-deploy" not in result.stdout


def test_on_deploy_fails_with_2_when_the_env_file_is_missing(tmp_path: Path) -> None:
    result = subprocess.run(
        [str(_REPO_ROOT / "scripts" / "on-deploy")],
        env={"PATH": os.environ["PATH"], "CONVEYOR_ENV_FILE": str(tmp_path / "missing.env")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "not found" in result.stderr


def _with_secret(tmp_path: Path) -> Path:
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "conveyor.env").write_text(
        "CONVEYOR_ALLOWED_HOSTS=conveyor.hcma.info\nCONVEYOR_WEBHOOK_SECRET=filled\n"
    )
    return conf / "conveyor.env"


def test_setup_service_hands_its_env_file_to_on_deploy(tmp_path: Path) -> None:
    env_file = _with_secret(tmp_path)
    out = _dry_run(tmp_path).stdout
    assert f"env CONVEYOR_ENV_FILE={env_file} " in out
    assert out.index("on-deploy") < out.index("would install this unit")


def test_an_existing_env_file_that_misses_the_host_is_reported(tmp_path: Path) -> None:
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "conveyor.env").write_text(
        "CONVEYOR_ALLOWED_HOSTS=other.example\nCONVEYOR_WEBHOOK_SECRET=x\n"
    )
    result = _dry_run(tmp_path)
    assert "does not list conveyor.hcma.info" in result.stdout
    assert "kept the existing file" in result.stdout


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


def test_the_env_file_is_never_sourced_or_expanded_by_on_deploy() -> None:
    lines = [
        line
        for line in (_REPO_ROOT / "scripts" / "on-deploy").read_text().splitlines()
        if not line.lstrip().startswith("#")
    ]
    assert not [line for line in lines if re.match(r"\s*(source|eval|\.)\s", line)]
    assert not [line for line in lines if "--env-file" in line]


@pytest.mark.parametrize("value", ['""', "''", "", "   ", " \t"])
def test_a_blank_or_quoted_empty_webhook_secret_counts_as_empty(tmp_path: Path, value: str) -> None:
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "conveyor.env").write_text(
        f"CONVEYOR_ALLOWED_HOSTS=conveyor.hcma.info\nCONVEYOR_WEBHOOK_SECRET={value}\n"
    )
    result = _dry_run(tmp_path)
    assert "NOT enabled and NOT started" in result.stdout
    assert "systemctl enable" not in result.stdout


def test_a_set_webhook_secret_enables_deploys_and_restarts(tmp_path: Path) -> None:
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "conveyor.env").write_text(
        "CONVEYOR_ALLOWED_HOSTS=conveyor.hcma.info\nCONVEYOR_WEBHOOK_SECRET='s3cret'\n"
    )
    result = _dry_run(tmp_path)
    assert "systemctl enable conveyor.service" in result.stdout
    assert f"CONVEYOR_ENV_FILE={conf}/conveyor.env" in result.stdout
    assert "systemctl restart conveyor.service" in result.stdout
    assert "s3cret" not in result.stdout


def test_the_last_webhook_secret_line_wins_as_in_systemd(tmp_path: Path) -> None:
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "conveyor.env").write_text(
        "CONVEYOR_ALLOWED_HOSTS=conveyor.hcma.info\n"
        "CONVEYOR_WEBHOOK_SECRET=\n"
        "CONVEYOR_WEBHOOK_SECRET=filled\n"
    )
    assert "systemctl restart conveyor.service" in _dry_run(tmp_path).stdout
    (conf / "conveyor.env").write_text(
        "CONVEYOR_ALLOWED_HOSTS=conveyor.hcma.info\n"
        "CONVEYOR_WEBHOOK_SECRET=filled\n"
        "CONVEYOR_WEBHOOK_SECRET=\n"
    )
    assert "NOT enabled and NOT started" in _dry_run(tmp_path).stdout


def test_the_unit_is_enabled_only_after_on_deploy(tmp_path: Path) -> None:
    _with_secret(tmp_path)
    out = _dry_run(tmp_path).stdout
    assert out.index("scripts/on-deploy") < out.index("would install this unit")
    assert out.index("scripts/on-deploy") < out.index("systemctl enable")
    assert out.index("systemctl enable") < out.index("systemctl restart")


def _fake_uv(tmp_path: Path) -> tuple[Path, Path]:
    """A `uv` that records its arguments and fails on the step named by FAKE_UV_FAIL_ON."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "uv.log"
    uv = bin_dir / "uv"
    uv.write_text(
        "#!/usr/bin/env bash\n"
        'echo "$* db=${DATABASE_URL:-unset} k=${CONVEYOR_SECRET_KEY:-unset}" >>"$FAKE_UV_LOG"\n'
        'if [[ -n "${FAKE_UV_FAIL_ON:-}" && "$*" == *"${FAKE_UV_FAIL_ON}"* ]]; then exit 7; fi\n'
    )
    uv.chmod(0o755)
    return bin_dir, log


def _on_deploy(
    tmp_path: Path, extra_env_lines: str = "", **env: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    env_file = _with_secret(tmp_path)
    if extra_env_lines:
        env_file.write_text(env_file.read_text() + extra_env_lines)
    bin_dir, log = _fake_uv(tmp_path)
    result = subprocess.run(
        [str(_REPO_ROOT / "scripts" / "on-deploy")],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "CONVEYOR_ENV_FILE": str(env_file),
            "FAKE_UV_LOG": str(log),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


def test_on_deploy_syncs_then_migrates_then_collects_static(tmp_path: Path) -> None:
    result, calls = _on_deploy(tmp_path)
    assert result.returncode == 0, result.stderr
    assert len(calls) == 3
    assert calls[0].startswith("sync ")
    assert calls[1].startswith("run ") and "manage.py migrate" in calls[1]
    assert calls[2].startswith("run ") and "manage.py collectstatic" in calls[2]
    assert not any("--env-file" in c for c in calls)


def test_a_failing_migrate_stops_on_deploy_before_collectstatic(tmp_path: Path) -> None:
    result, calls = _on_deploy(tmp_path, FAKE_UV_FAIL_ON="migrate")
    assert result.returncode == 7
    assert not any("collectstatic" in c for c in calls)
    assert "dependencies, migrations and static files are current" not in result.stdout


def test_inherited_application_settings_do_not_reach_the_deploy_commands(tmp_path: Path) -> None:
    result, calls = _on_deploy(
        tmp_path, DATABASE_URL="sqlite:////elsewhere.db", CONVEYOR_SECRET_KEY="inherited"
    )
    assert result.returncode == 0, result.stderr
    assert calls
    # The inherited key is dropped; only the on-deploy throwaway stands in for it.
    assert all(c.endswith("db=unset k=on-deploy-only-not-the-service-key") for c in calls)


@pytest.mark.parametrize("name", ["CONF_DIR", "SCRATCH_DIR"])
def test_a_relative_directory_is_refused(tmp_path: Path, name: str) -> None:
    result = _dry_run(tmp_path, **{name: "relative/dir"})
    assert result.returncode == 1
    assert "must be an absolute path" in result.stderr


def test_an_empty_secret_installs_the_unit_then_disables_and_stops_an_earlier_one(
    tmp_path: Path,
) -> None:
    out = _dry_run(tmp_path).stdout
    assert "would install this unit" in out
    assert out.index("would install this unit") < out.index(
        "systemctl disable --now conveyor.service"
    )
    assert "scripts/on-deploy" not in out
    assert "systemctl enable" not in out


def test_spaces_around_the_equals_sign_and_the_value_are_read_as_systemd_reads_them(
    tmp_path: Path,
) -> None:
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "conveyor.env").write_text(
        "CONVEYOR_ALLOWED_HOSTS=conveyor.hcma.info\n  CONVEYOR_WEBHOOK_SECRET =  filled  \n"
    )
    assert "systemctl restart conveyor.service" in _dry_run(tmp_path).stdout


def test_the_state_directory_is_made_owner_only_on_every_run(tmp_path: Path) -> None:
    out = _dry_run(tmp_path).stdout
    assert f"chmod 700 {tmp_path}/scratch" in out
    assert out.index("mkdir -p") < out.index("chmod 700")


def test_on_deploy_reads_the_env_file_literally_like_systemd(tmp_path: Path) -> None:
    env_file = tmp_path / "conf" / "conveyor.env"
    env_file.parent.mkdir()
    env_file.write_text(
        "DB_NAME=production\n"
        "DATABASE_URL=sqlite:////state/${DB_NAME}.sqlite3\n"
        "CONVEYOR_SECRET_KEY = 'quoted key'\n"
        "# CONVEYOR_DEBUG=1\n"
    )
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
    calls = log.read_text().splitlines()
    assert all("db=sqlite:////state/${DB_NAME}.sqlite3 " in c for c in calls)
    assert all(c.endswith("k=quoted key") for c in calls)


@pytest.mark.parametrize("scratch", ["/tmp/conveyor", "/var/tmp/conveyor", "/tmp"])
def test_a_state_directory_hidden_by_private_tmp_is_refused(tmp_path: Path, scratch: str) -> None:
    result = _dry_run(tmp_path, SCRATCH_DIR=scratch, CONVEYOR_PRIVATE_TMP_DIRS="/tmp /var/tmp")
    assert result.returncode == 1
    assert "PrivateTmp hides" in result.stderr


@pytest.mark.parametrize(
    "line",
    [
        "DATABASE_URL=sqlite:////state/a\\ b.sqlite3",
        "CONVEYOR_SECRET_KEY=abc\\",
        "  CONVEYOR_DEBUG=\\0",
    ],
)
def test_a_backslash_in_the_env_file_is_refused_before_anything_runs(
    tmp_path: Path, line: str
) -> None:
    env_file = tmp_path / "conveyor.env"
    env_file.write_text(f"CONVEYOR_ALLOWED_HOSTS=conveyor.hcma.info\n{line}\nNEXT=1\n")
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
    assert result.returncode == 2
    assert "line 2 has a backslash" in result.stderr
    assert not log.exists()


def test_a_commented_line_may_contain_a_backslash(tmp_path: Path) -> None:
    result, calls = _on_deploy(tmp_path, "# a note with a \\ in it\n")
    assert result.returncode == 0, result.stderr
    assert len(calls) == 3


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


def test_a_fresh_install_keeps_both_secrets_out_of_the_env_file_and_makes_the_key(
    tmp_path: Path,
) -> None:
    out = _dry_run(tmp_path).stdout
    assert "would encrypt the secret-key credential" in out
    assert "systemd-creds encrypt --name=secret-key" in out
    assert "CONVEYOR_SECRET_KEY=" not in out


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

"""scripts/on-deploy with secrets that live in credentials (no systemd, no network)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.test_deploy_files import _REPO_ROOT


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
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "uv.log"
    uv = bin_dir / "uv"
    uv.write_text(
        "#!/usr/bin/env bash\n"
        'echo "k=${CONVEYOR_SECRET_KEY:-unset} w=${CONVEYOR_WEBHOOK_SECRET:-unset}"'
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
    assert all(call == "k=real-key w=real-hook" for call in calls)


def _with_env_secrets(tmp_path: Path) -> Path:
    conf = tmp_path / "conf"
    conf.mkdir()
    env_file = conf / "conveyor.env"
    env_file.write_text("CONVEYOR_SECRET_KEY=real-key\nCONVEYOR_WEBHOOK_SECRET=real-hook\n")
    return env_file

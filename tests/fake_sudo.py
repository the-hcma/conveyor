"""A stub `sudo` for the deploy tests: it logs its arguments and changes nothing."""

from __future__ import annotations

import os
from pathlib import Path


def fake_sudo(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A `sudo` that logs its arguments, keeps what systemd-creds is piped, changes nothing."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "sudo.log"
    piped = tmp_path / "sudo.stdin"
    sudo = bin_dir / "sudo"
    sudo.write_text(
        "#!/usr/bin/env bash\n"
        '[[ "${1:-}" == -n ]] && shift\n'
        'if [[ "${1:-}" == test ]]; then exit "${FAKE_SUDO_TEST_RESULT:-1}"; fi\n'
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


def env_with_fake_sudo(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    bin_dir, log, piped = fake_sudo(tmp_path)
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

"""Secrets come from systemd credentials when the unit loads them, else from the environment."""

from __future__ import annotations

from pathlib import Path

import pytest

from conveyor import settings


def test_a_credential_file_wins_over_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "webhook-secret").write_text("from-credential\n")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("CONVEYOR_WEBHOOK_SECRET", "from-env")
    assert settings._secret("CONVEYOR_WEBHOOK_SECRET", "webhook-secret") == "from-credential"


def test_only_the_trailing_newline_is_stripped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "secret-key").write_text("  padded value \r\n")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    assert settings._secret("CONVEYOR_SECRET_KEY", "secret-key") == "  padded value "


def test_the_environment_is_used_when_the_credential_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("CONVEYOR_WEBHOOK_SECRET", "from-env")
    assert settings._secret("CONVEYOR_WEBHOOK_SECRET", "webhook-secret") == "from-env"


def test_the_environment_is_used_without_a_credentials_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setenv("CONVEYOR_SECRET_KEY", "from-env")
    assert settings._secret("CONVEYOR_SECRET_KEY", "secret-key") == "from-env"


def test_nothing_set_gives_an_empty_string(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.delenv("CONVEYOR_WEBHOOK_SECRET", raising=False)
    assert settings._secret("CONVEYOR_WEBHOOK_SECRET", "webhook-secret") == ""

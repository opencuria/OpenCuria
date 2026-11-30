"""Invalid settings stop the runner with readable messages; CLI flags override."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from src import main
from src.config import RunnerSettings


@pytest.fixture
def configured(tmp_path, monkeypatch: pytest.MonkeyPatch) -> list[RunnerSettings]:
    """Run from an empty directory and record the settings logging is set up with."""
    for name in ("RUNNER_BACKEND_URL", "RUNNER_LOG_FORMAT", "RUNNER_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(RunnerSettings.model_config, "env_file", ".env")
    calls: list[RunnerSettings] = []
    monkeypatch.setattr(main, "_configure_logging", calls.append)
    return calls


@pytest.mark.parametrize(
    ("dotenv", "message"),
    [
        (
            "RUNNER_BACKEND_URL=http://10.1.2.3:8000",
            "  RUNNER_BACKEND_URL uses plain HTTP to a remote host",
        ),
        (
            "RUNNER_LOG_FORMAT=xml",
            "  RUNNER_LOG_FORMAT: Input should be 'json' or 'console'",
        ),
    ],
)
def test_invalid_settings_exit_with_readable_messages(
    configured: list[RunnerSettings], dotenv: str, message: str
) -> None:
    Path(".env").write_text(dotenv)

    result = CliRunner().invoke(main.app, [])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"Invalid runner configuration:\n{message}")
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert configured == []
    assert CliRunner().invoke(main.app, ["--help"]).exit_code == 0


def test_cli_flags_override_invalid_settings(configured: list[RunnerSettings]) -> None:
    Path(".env").write_text("RUNNER_BACKEND_URL=http://10.1.2.3:8000")

    result = CliRunner().invoke(main.app, ["-b", "https://backend.example.com"])

    # Valid now, so the runner gets as far as asking for its token.
    assert result.exit_code == 1
    assert [settings.backend_url for settings in configured] == [
        "https://backend.example.com"
    ]

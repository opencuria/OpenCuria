"""Shared pytest configuration for the runner test suite."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.config import RunnerSettings
from src.services.operation_journal import Journal


@pytest.fixture(autouse=True)
def isolated_runner_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep unit tests independent of the deployment's private dotenv file."""
    monkeypatch.setitem(RunnerSettings.model_config, "env_file", None)


@pytest.fixture(autouse=True)
def operation_journals_closed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Close the operation journals a test opened, as the runner's stop does.

    Tests open journals directly and through the runner application and
    leave them open for their assertions; each holds a lock file and a
    SQLite connection until the test ends.
    """
    opened: list[Journal] = []
    open_journal = Journal.__init__

    def tracked(self: Journal, *args, **kwargs) -> None:
        open_journal(self, *args, **kwargs)
        opened.append(self)

    monkeypatch.setattr(Journal, "__init__", tracked)
    yield
    for journal in opened:
        journal.close()


@pytest.fixture
def git_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Keep scratch repositories independent of the host's Git configuration.

    Leaked ``GIT_*`` variables or a global gitconfig would redirect scratch
    repositories or override the commit identities the tests assert.
    """
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    home = str(tmp_path_factory.mktemp("git-home"))
    for key, value in {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "HOME": home,
        "XDG_CONFIG_HOME": home,
    }.items():
        monkeypatch.setenv(key, value)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skip process-control tests when Linux /proc is unavailable."""
    skip_proc = pytest.mark.skip(reason="requires Linux /proc")
    has_proc = Path("/proc").is_dir()
    for item in items:
        if not has_proc and (
            "test_managed_streams.py" in item.nodeid
            or "test_wrapper_pidfile" in item.nodeid
        ):
            item.add_marker(skip_proc)

"""Shared pytest configuration for the runner test suite."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
import structlog

from src.config import RunnerSettings
from src.runtime import guest_paths
from src.services.operation_journal import Journal
from tests.support.guest import LocalGuest, short_directory

# This host may be a guest itself. Paths that are computed before a test has its
# own directory, as constants of modules are, can never be created.
guest_paths.GUEST_CONTROL_ROOT = "/dev/null/streams"

# The default prints the variables of every frame, which takes the event loop
# seconds on a busy machine. The runner's own configuration does not do it either.
structlog.configure(
    processors=[
        *structlog.get_config()["processors"][:-1],
        structlog.dev.ConsoleRenderer(
            exception_formatter=structlog.dev.plain_traceback
        ),
    ]
)


@pytest.fixture(autouse=True)
def isolated_runner_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep unit tests independent of the deployment's private dotenv file."""
    monkeypatch.setitem(RunnerSettings.model_config, "env_file", None)


@pytest.fixture(autouse=True)
def guest_control_root(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Give managed processes a directory; what a test leaves running ends here."""
    with short_directory() as root:
        monkeypatch.setattr("src.runtime.guest_paths.GUEST_CONTROL_ROOT", str(root))
        yield root
        LocalGuest(root).close_all()


@pytest.fixture(autouse=True)
def no_foreign_disk_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep recovery from waiting for the disk helpers of other tests and programs.

    The runner looks for them (``qemu-img`` and the like) among all processes of the
    host. A test of that wait replaces the answer itself.
    """
    for module in ("src.operations.executor", "src.service"):
        monkeypatch.setattr(f"{module}.disk_helpers_active", lambda: False)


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

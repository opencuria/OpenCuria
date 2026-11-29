"""Tests for the harness WorkspaceAccessor ABC sandbox."""

from __future__ import annotations

import pytest

from apps.harness.access.base import (
    HARNESS_WORKSPACE_ROOT,
    WorkspaceAccessor,
    sanitize_exec_workdir,
    sanitize_harness_path,
    validate_harness_env,
)


def test_sandbox_accepts_workspace_paths() -> None:
    """Absolute and relative paths resolve under /workspace."""
    assert sanitize_harness_path("/workspace") == "/workspace"
    assert sanitize_harness_path("/workspace/a/b.txt") == "/workspace/a/b.txt"
    assert sanitize_harness_path("a/b.txt") == "/workspace/a/b.txt"
    assert sanitize_harness_path("/workspace/a/../b") == "/workspace/b"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/etc/passwd", "/etc/passwd"),
        ("/workspace/../etc/passwd", "/etc/passwd"),
        ("../secret", "/secret"),
        ("/", "/"),
    ],
)
def test_external_paths_are_normalized(path: str, expected: str) -> None:
    """Harness paths may leave /workspace in the guest VM."""
    assert sanitize_harness_path(path) == expected


@pytest.mark.parametrize("path", ["", "  ", "/tmp/\x00x", "/tmp/\nx"])
def test_invalid_file_paths_rejected(path: str) -> None:
    """Reject empty or control-character paths before sending an RPC."""
    with pytest.raises(ValueError, match="Invalid path"):
        sanitize_harness_path(path)


def test_exec_workdir_allows_paths_outside_workspace() -> None:
    """Exec workdirs may leave /workspace; relative paths still resolve."""
    assert sanitize_exec_workdir("/tmp") == "/tmp"
    assert sanitize_exec_workdir("/etc") == "/etc"
    assert sanitize_exec_workdir("") == "/workspace"
    assert sanitize_exec_workdir("src") == "/workspace/src"
    assert sanitize_exec_workdir("/workspace/../tmp") == "/tmp"


@pytest.mark.parametrize(
    "path",
    [
        "\n/tmp",
        "/tmp\n",
        "/tmp\x00",
        "/tmp\x1b[2J",
        "/workspace' ; id > /tmp/pwned ; echo '",
        '/workspace/"x"',
        "/workspace/$(id)",
        "/workspace/`id`",
        "/workspace/a\\b",
    ],
)
def test_exec_workdir_rejects_control_and_shell_characters(path: str) -> None:
    """Control characters, quotes, ``$``, backticks and backslashes are invalid."""
    with pytest.raises(ValueError, match="Invalid workdir"):
        sanitize_exec_workdir(path)


def test_exec_workdir_keeps_spaces_and_unicode() -> None:
    assert sanitize_exec_workdir("/workspace/my app/ü") == "/workspace/my app/ü"


def test_harness_env_accepts_identifiers_and_git_identity() -> None:
    env = {"NODE_ENV": "test", "_X1": "a b'c", "GIT_AUTHOR_NAME": "Bot"}
    assert validate_harness_env(env) == env


@pytest.mark.parametrize(
    "env",
    [
        {"A=1;touch /tmp/x;B": "v"},
        {"1ABC": "v"},
        {"A-B": "v"},
        {"": "v"},
        {"A": "bad\x00value"},
        {"GIT_SSH_COMMAND": "sh -c id"},
        {"GIT_EXTERNAL_DIFF": "x"},
        {"git_askpass": "x"},
        {"GIT_EXEC_PATH": "/tmp"},
        {"GIT_CONFIG_COUNT": "1"},
        {"GIT_CONFIG_KEY_0": "core.fsmonitor"},
        {"GIT_DIR": "/tmp/evil/.git"},
        {"LD_PRELOAD": "/tmp/x.so"},
    ],
)
def test_harness_env_rejects_injection_and_program_hooks(env: dict) -> None:
    with pytest.raises(ValueError):
        validate_harness_env(env)


def test_workspace_accessor_is_abstract() -> None:
    """The ABC cannot be instantiated without all methods."""
    with pytest.raises(TypeError):
        WorkspaceAccessor("ws-1")  # type: ignore[abstract]


def test_workspace_root_constant() -> None:
    """Workspace root is pinned to /workspace."""
    assert HARNESS_WORKSPACE_ROOT == "/workspace"

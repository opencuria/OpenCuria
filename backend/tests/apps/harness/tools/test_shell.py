"""The shell tools: bash, glob, grep and list, and external directory detection."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from apps.harness.access.base import ExecResult
from apps.harness.tools.base import ToolContext, ToolError
from apps.harness.tools.shell import (
    BASH_MAX_TIMEOUT,
    BashArgs,
    BashTool,
    GlobTool,
    GrepTool,
    ListTool,
)
from tests.apps.harness.support.fakes import FakeAccessor


def _ctx(accessor: FakeAccessor) -> ToolContext:
    return ToolContext(session_id="sess-1", workspace_id="ws-1", accessor=accessor)


async def test_bash_happy_path() -> None:
    """Bash returns combined output on exit 0."""
    accessor = FakeAccessor(
        exec_result=ExecResult(exit_code=0, stdout="out", stderr="err")
    )
    result = await BashTool().execute({"command": "echo hi"}, _ctx(accessor))
    assert result.output == "out\nerr"
    assert result.metadata["exit_code"] == 0


async def test_bash_nonzero_raises() -> None:
    """Non-zero exits raise ToolError with the output attached."""
    accessor = FakeAccessor(exec_result=ExecResult(exit_code=2, stdout="o", stderr="e"))
    with pytest.raises(ToolError, match=r"exit.*2"):
        await BashTool().execute({"command": "false"}, _ctx(accessor))


def test_bash_timeout_rejects_above_max() -> None:
    """Timeouts above 20 minutes fail schema validation."""
    with pytest.raises(ValidationError):
        BashArgs(command="echo hi", timeout=BASH_MAX_TIMEOUT + 1)


async def test_bash_allowed_env_passes_through() -> None:
    """Benign env vars reach the accessor unchanged."""
    accessor = FakeAccessor(exec_result=ExecResult(exit_code=0, stdout="ok", stderr=""))
    result = await BashTool().execute(
        {"command": "echo hi", "env": {"FOO": "1", "MY_APP_X": "y"}},
        _ctx(accessor),
    )
    assert result.output == "ok"


async def test_bash_invalid_workdir_rejected() -> None:
    """A workdir with a newline is rejected before exec."""
    accessor = FakeAccessor()
    with pytest.raises(ToolError, match="Invalid workdir"):
        await BashTool().execute(
            {"command": "pwd", "workdir": "/srv\n"}, _ctx(accessor)
        )
    assert accessor.exec_calls == []


@pytest.mark.parametrize(
    "key", ["LD_PRELOAD", "PATH", "PYTHONPATH", "HOME", "ld_preload"]
)
async def test_bash_blocked_env_rejected(key: str) -> None:
    """Shell/runtime search-path overrides are blocked with a clear error."""
    accessor = FakeAccessor(exec_result=ExecResult(exit_code=0, stdout="ok", stderr=""))
    with pytest.raises(ToolError, match=key.split("_")[0]):
        await BashTool().execute(
            {"command": "echo hi", "env": {key: "evil"}}, _ctx(accessor)
        )
    assert accessor.exec_calls == []


def test_detect_external_directory_cases() -> None:
    """External paths gate; workspace paths and devices do not."""
    from apps.harness.tools.shell import detect_external_directory

    assert detect_external_directory("cat /etc/passwd") is True
    assert detect_external_directory("ls /workspace/foo") is False
    assert detect_external_directory("echo hi") is False
    assert detect_external_directory("cat /workspace/../etc/passwd") is True
    assert detect_external_directory("cat /dev/null < /workspace/a") is False
    assert detect_external_directory("") is False


async def test_glob_happy_path(fake_accessor) -> None:
    """Glob lists matching files via the fake find output."""
    result = await GlobTool().execute({"pattern": "**/*.txt"}, _ctx(fake_accessor))
    assert "/workspace/a.txt" in result.output


async def test_grep_happy_path() -> None:
    """Grep returns runner search lines."""
    accessor = FakeAccessor(
        exec_result=ExecResult(exit_code=0, stdout="/workspace/a.txt:1:hello")
    )
    result = await GrepTool().execute({"pattern": "hello"}, _ctx(accessor))
    assert "hello" in result.output
    external = await GrepTool().execute(
        {"pattern": "KEY", "path": "/etc"}, _ctx(accessor)
    )
    assert external.metadata["path"] == "/etc"


async def test_list_happy_path(fake_accessor) -> None:
    """List returns directory entries."""
    result = await ListTool().execute({"path": "/workspace"}, _ctx(fake_accessor))
    assert "file a.txt" in result.output
    assert result.metadata["count"] == 1


def test_detect_external_directory_windows_guest() -> None:
    """Windows drive/UNC paths outside C:\\workspace gate; MSYS aliases do not."""
    from apps.harness.access.guest import WINDOWS_GUEST
    from apps.harness.tools.shell import detect_external_directory

    def external(command: str) -> bool:
        return detect_external_directory(command, WINDOWS_GUEST)

    assert external('type "C:\\Users\\root\\.ssh\\id_rsa"') is True
    assert external("powershell.exe -c Get-Content D:/data/x") is True
    assert external("dir '\\\\server\\share\\x'") is True
    assert external('type "C:\\workspace\\..\\Windows\\win.ini"') is True
    assert external("cat /c/Users/root/.bashrc") is True
    assert external("cat /etc/passwd") is True
    assert external("ls /c/workspace/src") is False
    assert external('type "C:\\workspace\\src\\a.py"') is False
    assert external("cat c:/Workspace/a.py /workspace/b.py") is False
    assert external("git log --format=%H:%s") is False
    # Linux guests keep today's detection.
    assert detect_external_directory('type "C:\\Users\\root\\x"') is False
    assert detect_external_directory("ls /c/workspace/src") is True


def test_dispatcher_flags_windows_external_paths_for_the_guest() -> None:
    """The permission gate detects external paths with the run's guest."""
    from apps.harness.access.guest import WINDOWS_GUEST
    from apps.harness.tools.invocation import _detect_external_directory

    action = 'type "C:\\Users\\root\\x"'
    assert _detect_external_directory("bash", action, WINDOWS_GUEST) is True
    assert _detect_external_directory("process_start", action, WINDOWS_GUEST) is True
    assert _detect_external_directory("read", action, WINDOWS_GUEST) is False
    assert _detect_external_directory("bash", action) is False


def test_shell_permission_action_covers_workdir_and_env() -> None:
    """Rules for a bare command never cover another directory or environment."""
    from apps.harness.tools.shell import shell_permission_action

    assert shell_permission_action({"command": "git status"}) == "git status"
    assert (
        shell_permission_action({"command": "git status", "workdir": "/workspace/"})
        == "git status"
    )
    assert (
        shell_permission_action(
            {"command": "git status", "workdir": "/workspace/app"},
            cwd="/workspace/app",
        )
        == "git status"
    )
    assert (
        shell_permission_action({"command": "git status", "workdir": "/srv/repo x"})
        == "cd '/srv/repo x' && git status"
    )
    assert (
        shell_permission_action(
            {"command": "git status", "env": {"NODE_OPTIONS": "--require /x.js"}}
        )
        == "env NODE_OPTIONS='--require /x.js' git status"
    )


async def test_bash_maps_windows_workdirs_on_windows_guests() -> None:
    """The bash workdir accepts the native workspace spelling."""
    from apps.harness.access.guest import WINDOWS_GUEST

    accessor = FakeAccessor()
    accessor.guest = WINDOWS_GUEST
    await BashTool().execute(
        {"command": "ls", "workdir": "C:\\workspace\\app"}, _ctx(accessor)
    )
    assert accessor.exec_calls[-1][1] == "/workspace/app"
    with pytest.raises(ToolError, match="Invalid workdir"):
        await BashTool().execute(
            {"command": "ls", "workdir": "C:\\Users"}, _ctx(accessor)
        )

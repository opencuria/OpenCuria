"""Run-local execution environment over a shared workspace accessor."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from apps.harness.access.base import MissingAccessor
from apps.harness.access.environment import ExecutionEnvironmentAccessor
from apps.harness.access.guest import LINUX_GUEST, WINDOWS_GUEST
from apps.harness.access.process_launch import (
    BackgroundProcessLaunch,
    ProcessStreamLaunch,
)

BINDING = {"DISPLAY": ":1", "XAUTHORITY": "/root/.Xauthority"}

_DELEGATED = (
    "exec_wait",
    "open_process",
    "process_start",
    "read_file",
    "read_file_no_follow",
    "write_file",
    "list_dir",
    "desktop_action",
    "process_list",
    "process_get",
    "process_stop",
    "process_restart",
    "process_delete",
    "ensure_runtime_artifact",
    "open_tcp",
)


def _recording(monkeypatch) -> tuple[MissingAccessor, dict[str, AsyncMock]]:
    """A wrapped accessor whose every operation records its call."""
    raw = MissingAccessor("workspace")
    mocks = {name: AsyncMock(return_value=f"{name}-result") for name in _DELEGATED}
    for name, mock in mocks.items():
        monkeypatch.setattr(raw, name, mock)
    return raw, mocks


async def test_execution_environment_is_run_local_and_helpers_stay_empty(
    monkeypatch,
):
    raw = MissingAccessor("workspace")
    exec_wait, open_process, process_start = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(raw, "exec_wait", exec_wait)
    monkeypatch.setattr(raw, "open_process", open_process)
    monkeypatch.setattr(raw, "process_start", process_start)
    binding = {"DISPLAY": ":1", "XAUTHORITY": "/root/.Xauthority"}
    accessor = ExecutionEnvironmentAccessor(raw, binding)
    await accessor.exec_wait("gui")
    assert exec_wait.call_args.kwargs["env"] == binding
    await accessor.exec_wait("xvfb-test", env={"DISPLAY": ":99"})
    assert exec_wait.call_args.kwargs["env"]["DISPLAY"] == ":99"
    for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        owner = {"lease_id": "owner", "epoch": "e"}
        await accessor.open_process(
            ProcessStreamLaunch(["agent"], env={key: "/config"}, owner=owner)
        )
        assert open_process.call_args.args[0].env == {**binding, key: "/config"}
    await accessor.open_process(
        ProcessStreamLaunch(["helper"], env={}, process_profile="helper")
    )
    assert open_process.call_args.args[0].env == {}
    await accessor.process_start(
        BackgroundProcessLaunch("gui", name="app", session_id="s", kind="temp")
    )
    assert process_start.call_args.args[0].env == binding
    # A second run using the raw accessor does not inherit another run's policy.
    await raw.exec_wait("ordinary")
    assert "env" not in exec_wait.call_args.kwargs


async def test_exec_wait_keeps_the_command_options_and_merges_the_binding(
    monkeypatch,
):
    raw, mocks = _recording(monkeypatch)
    accessor = ExecutionEnvironmentAccessor(raw, BINDING)
    result = await accessor.exec_wait(
        ["make"], workdir="/workspace/app", env={"CI": "1"}, timeout=7.5
    )
    assert result == "exec_wait-result"
    mocks["exec_wait"].assert_awaited_once_with(
        ["make"], workdir="/workspace/app", env={**BINDING, "CI": "1"}, timeout=7.5
    )


async def test_background_processes_keep_their_launch_and_caller_values_win(
    monkeypatch,
):
    raw, mocks = _recording(monkeypatch)
    accessor = ExecutionEnvironmentAccessor(raw, BINDING)
    launch = BackgroundProcessLaunch(
        "npm start",
        name="web",
        workdir="/workspace/web",
        env={"DISPLAY": ":7", "PORT": "3000"},
        session_id="session",
        kind="temp",
    )
    assert await accessor.process_start(launch) == "process_start-result"
    sent = mocks["process_start"].call_args.args[0]
    assert sent.env == {**BINDING, "DISPLAY": ":7", "PORT": "3000"}
    assert (sent.command, sent.name, sent.workdir) == (
        "npm start",
        "web",
        "/workspace/web",
    )
    assert (sent.session_id, sent.kind) == ("session", "temp")
    # The caller's launch object itself is never changed.
    assert launch.env == {"DISPLAY": ":7", "PORT": "3000"}


@pytest.mark.parametrize(
    ("env", "profile", "expected"),
    [
        pytest.param(None, None, {}, id="no-environment"),
        pytest.param({"PATH": "/bin"}, None, {"PATH": "/bin"}, id="plain-process"),
        pytest.param(
            {"CODEX_HOME": "/c", "DISPLAY": ":9"},
            "agent",
            {**BINDING, "CODEX_HOME": "/c", "DISPLAY": ":9"},
            id="agent-value-wins",
        ),
        pytest.param(
            {"CLAUDE_CONFIG_DIR": "/c"},
            "helper",
            {"CLAUDE_CONFIG_DIR": "/c"},
            id="helper-with-agent-config",
        ),
    ],
)
async def test_process_streams_get_the_binding_only_for_agent_launches(
    monkeypatch, env, profile, expected
):
    raw, mocks = _recording(monkeypatch)
    accessor = ExecutionEnvironmentAccessor(raw, BINDING)
    owner = {"lease_id": "lease", "epoch": "e"}
    launch = ProcessStreamLaunch(
        ["agent"],
        workdir="/w",
        env=env,
        timeout=3.0,
        owner=owner,
        process_profile=profile,
    )
    assert await accessor.open_process(launch) == "open_process-result"
    sent = mocks["open_process"].call_args.args[0]
    assert sent.env == expected
    assert (sent.command, sent.workdir, sent.timeout) == (["agent"], "/w", 3.0)
    assert (sent.owner, sent.process_profile) == (owner, profile)


async def test_binding_is_copied_when_the_environment_is_created(monkeypatch):
    raw, mocks = _recording(monkeypatch)
    binding = dict(BINDING)
    accessor = ExecutionEnvironmentAccessor(raw, binding)
    binding["DISPLAY"] = ":42"
    binding["EXTRA"] = "1"
    await accessor.exec_wait("gui")
    assert mocks["exec_wait"].call_args.kwargs["env"] == BINDING


def test_workspace_and_guest_come_from_the_wrapped_accessor(monkeypatch):
    windows = MissingAccessor("windows-workspace")
    windows.guest = WINDOWS_GUEST
    wrapped = ExecutionEnvironmentAccessor(windows, {})
    assert (wrapped.workspace_id, wrapped.guest) == ("windows-workspace", WINDOWS_GUEST)
    # A wrapped accessor without a usable guest is read as Linux.
    odd = MissingAccessor("odd")
    monkeypatch.setattr(odd, "guest", "windows")
    assert ExecutionEnvironmentAccessor(odd, {}).guest == LINUX_GUEST


@pytest.mark.parametrize(
    ("method", "args", "kwargs", "expected_args", "expected_kwargs"),
    [
        ("read_file", ("/a", 10), {}, ("/a", 10), {}),
        ("read_file_no_follow", ("/a",), {"max_size": 5}, ("/a", 5), {}),
        ("write_file", ("/a", b"x", 0o600), {}, ("/a", b"x", 0o600), {}),
        ("list_dir", ("/d",), {}, ("/d",), {}),
        ("desktop_action", ("click", {"x": 1}, 2.0), {}, ("click", {"x": 1}, 2.0), {}),
        ("process_list", (), {"session_id": "s"}, (), {"session_id": "s"}),
        ("process_get", ("p",), {"session_id": "s"}, ("p",), {"session_id": "s"}),
        ("process_stop", ("p",), {"session_id": None}, ("p",), {"session_id": None}),
        ("process_restart", ("p",), {"session_id": "s"}, ("p",), {"session_id": "s"}),
        ("process_delete", ("p",), {}, ("p",), {}),
        ("ensure_runtime_artifact", ("node", "22"), {}, ("node", "22"), {}),
        (
            "open_tcp",
            ("db", 5432),
            {"tls": True, "server_hostname": "db.local", "timeout": 4.0},
            ("db", 5432),
            {"tls": True, "server_hostname": "db.local", "timeout": 4.0},
        ),
    ],
)
async def test_other_operations_reach_the_wrapped_accessor_unchanged(
    monkeypatch,
    method: str,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    expected_args: tuple[Any, ...],
    expected_kwargs: dict[str, Any],
):
    raw, mocks = _recording(monkeypatch)
    accessor = ExecutionEnvironmentAccessor(raw, BINDING)
    result = await getattr(accessor, method)(*args, **kwargs)
    # write_file answers nothing; every other operation hands back the result.
    assert result == (None if method == "write_file" else f"{method}-result")
    mocks[method].assert_awaited_once_with(*expected_args, **expected_kwargs)

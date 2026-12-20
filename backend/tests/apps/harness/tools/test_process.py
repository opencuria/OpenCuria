"""Tests for the background-process harness tools."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from apps.harness.access.base import RunnerAccessorError
from apps.harness.access.process_launch import BackgroundProcessLaunch
from apps.harness.browser.local_login_files import LookupShell
from apps.harness.browser.local_logins import TestLogin, TestLoginFile
from apps.harness.tools.base import ToolContext, ToolError
from apps.harness.tools.process import (
    ProcessDeleteTool,
    ProcessGetTool,
    ProcessListTool,
    ProcessRestartTool,
    ProcessStartTool,
    ProcessStopTool,
)
from tests.apps.harness.support.fakes import FakeAccessor


def _ctx(accessor: FakeAccessor) -> ToolContext:
    return ToolContext(session_id="sess-1", workspace_id="ws-1", accessor=accessor)


async def test_process_start_happy_path(fake_accessor) -> None:
    """process_start returns the id, pid and log path hint."""
    tool = ProcessStartTool()
    result = await tool.execute(
        {"command": "python server.py", "name": "web"}, _ctx(fake_accessor)
    )
    assert "proc-1" in result.output
    assert "read /workspace/.opencuria/processes/proc-1.log" in result.output
    assert "work process" in result.output
    assert result.metadata["process_id"] == "proc-1"
    assert result.metadata["pid"] == 1234
    assert result.metadata["status"] == "running"
    assert result.metadata["name"] == "web"
    assert result.metadata["run_count"] == 1
    assert result.metadata["kind"] == "temp"
    assert tool.title(
        tool.coerce_args({"command": "python server.py", "name": "web"})
    ) == ("Start python server.py")


async def test_process_start_for_user_is_persistent(fake_accessor) -> None:
    """for_user=true starts a process that outlives the run for the user."""
    tool = ProcessStartTool()
    result = await tool.execute(
        {"command": "python server.py", "name": "web", "for_user": True},
        _ctx(fake_accessor),
    )
    assert result.metadata["kind"] == "persistent"
    assert "user can use it" in result.output
    assert "work process" not in result.output
    listed = await ProcessListTool().execute({}, _ctx(fake_accessor))
    assert "[user]" in listed.output
    assert (
        tool.title(
            tool.coerce_args(
                {"command": "python server.py", "name": "web", "for_user": True}
            )
        )
        == "Keep python server.py"
    )


async def test_process_start_same_name_restarts_in_place(fake_accessor) -> None:
    """Starting the same name twice reports a restart with run count +1."""
    tool = ProcessStartTool()
    await tool.execute(
        {"command": "python server.py", "name": "web"}, _ctx(fake_accessor)
    )
    second = await tool.execute(
        {"command": "python server.py --reload", "name": "web"},
        _ctx(fake_accessor),
    )
    assert "Restarted" in second.output
    assert "run 2" in second.output
    assert second.metadata["process_id"] == "proc-1"
    assert second.metadata["run_count"] == 2


async def test_process_start_rejects_empty_command(fake_accessor) -> None:
    """Empty commands fail fast with ToolError."""
    with pytest.raises(ToolError, match="command must not be empty"):
        await tool_start().execute(
            {"command": "  ", "name": "web"}, _ctx(fake_accessor)
        )


async def test_process_start_requires_name(fake_accessor) -> None:
    """Missing or blank names fail fast with ToolError."""
    with pytest.raises(ToolError, match="name"):
        await tool_start().execute({"command": "sleep 60"}, _ctx(fake_accessor))
    with pytest.raises(ToolError, match="name must not be empty"):
        await tool_start().execute(
            {"command": "sleep 60", "name": "  "}, _ctx(fake_accessor)
        )


@pytest.mark.parametrize("key", ["LD_PRELOAD", "PATH", "PYTHONPATH", "HOME"])
async def test_process_start_blocked_env_rejected(
    key: str, fake_accessor: FakeAccessor
) -> None:
    """Dangerous env keys are rejected before any accessor call."""
    before = dict(fake_accessor.processes)
    with pytest.raises(ToolError, match="blocked"):
        await ProcessStartTool().execute(
            {"command": "sleep 60", "name": "web", "env": {key: "evil"}},
            _ctx(fake_accessor),
        )
    assert fake_accessor.processes == before


def tool_start() -> ProcessStartTool:
    """Return a fresh ProcessStartTool."""
    return ProcessStartTool()


async def test_process_list_happy_path_and_empty() -> None:
    """process_list renders rows or the empty message."""
    empty = FakeAccessor()
    result = await ProcessListTool().execute({}, _ctx(empty))
    assert result.output == "No background processes running."
    assert result.metadata == {"count": 0, "processes": []}

    accessor = FakeAccessor()
    await ProcessStartTool().execute(
        {"command": "sleep 60", "name": "web"}, _ctx(accessor)
    )
    result = await ProcessListTool().execute({}, _ctx(accessor))
    assert "proc-1" in result.output
    assert "web" in result.output
    assert "sleep 60" in result.output
    assert "[user]" not in result.output
    assert result.metadata["count"] == 1


async def test_process_get_happy_path(fake_accessor) -> None:
    """process_get returns the status line plus full metadata."""
    await fake_accessor.process_start(BackgroundProcessLaunch("sleep 60", name="web"))
    result = await ProcessGetTool().execute(
        {"process_id": "proc-1"}, _ctx(fake_accessor)
    )
    assert "proc-1" in result.output
    assert result.metadata["process_id"] == "proc-1"

    with pytest.raises(ToolError, match="process_id must not be empty"):
        await ProcessGetTool().execute({"process_id": "  "}, _ctx(fake_accessor))


async def test_process_stop_happy_path(fake_accessor) -> None:
    """process_stop reports already-exited for finished records."""
    await fake_accessor.process_start(BackgroundProcessLaunch("sleep 60", name="web"))
    result = await ProcessStopTool().execute(
        {"process_id": "proc-1"}, _ctx(fake_accessor)
    )
    assert "proc-1" in result.output
    assert result.metadata["status"] == "exited"


async def test_process_restart_happy_path(fake_accessor) -> None:
    """process_restart bumps the run count and returns a new log path."""
    await fake_accessor.process_start(BackgroundProcessLaunch("sleep 60", name="web"))
    result = await ProcessRestartTool().execute(
        {"process_id": "proc-1"}, _ctx(fake_accessor)
    )
    assert "Restarted" in result.output
    assert "run 2" in result.output
    assert result.metadata["process_id"] == "proc-1"
    assert result.metadata["run_count"] == 2
    assert result.metadata["status"] == "running"
    assert "_r2.log" in result.output

    by_name = await ProcessRestartTool().execute(
        {"process_id": "web"}, _ctx(fake_accessor)
    )
    assert by_name.metadata["run_count"] == 3

    with pytest.raises(ToolError, match="process_id must not be empty"):
        await ProcessRestartTool().execute({"process_id": "  "}, _ctx(fake_accessor))


async def test_process_delete_happy_path(fake_accessor) -> None:
    """process_delete removes the record and confirms the id."""
    await fake_accessor.process_start(BackgroundProcessLaunch("sleep 60", name="web"))
    result = await ProcessDeleteTool().execute(
        {"process_id": "proc-1"}, _ctx(fake_accessor)
    )
    assert result.output == "Deleted background process proc-1."
    assert result.metadata == {"process_id": "proc-1", "deleted": True}
    assert fake_accessor.processes == {}

    with pytest.raises(ToolError, match="process_id must not be empty"):
        await ProcessDeleteTool().execute({"process_id": "  "}, _ctx(fake_accessor))


async def test_process_tools_translate_runner_errors() -> None:
    """Runner failures surface as ToolError for every tool."""
    failing = FakeAccessor(error=RunnerAccessorError("runner offline"))
    with pytest.raises(ToolError, match="runner offline"):
        await ProcessStartTool().execute(
            {"command": "sleep 1", "name": "web"}, _ctx(failing)
        )
    with pytest.raises(ToolError, match="runner offline"):
        await ProcessListTool().execute({}, _ctx(failing))
    with pytest.raises(ToolError, match="runner offline"):
        await ProcessGetTool().execute({"process_id": "proc-1"}, _ctx(failing))
    with pytest.raises(ToolError, match="runner offline"):
        await ProcessStopTool().execute({"process_id": "proc-1"}, _ctx(failing))
    with pytest.raises(ToolError, match="runner offline"):
        await ProcessRestartTool().execute({"process_id": "proc-1"}, _ctx(failing))
    with pytest.raises(ToolError, match="runner offline"):
        await ProcessDeleteTool().execute({"process_id": "proc-1"}, _ctx(failing))


@pytest.mark.parametrize(
    "error", [ValueError("unknown process"), TimeoutError("runner timed out")]
)
async def test_process_delete_reports_rejected_and_timed_out_calls(
    error: Exception,
) -> None:
    """process_delete turns rejected and timed-out calls into tool errors too."""
    with pytest.raises(ToolError, match=str(error)):
        await ProcessDeleteTool().execute(
            {"process_id": "proc-1"}, _ctx(FakeAccessor(error=error))
        )


async def test_process_tools_do_not_hide_programming_errors() -> None:
    """Only workspace failures become tool errors; a bug surfaces."""
    with pytest.raises(TypeError, match="bug"):
        await ProcessGetTool().execute(
            {"process_id": "proc-1"}, _ctx(FakeAccessor(error=TypeError("bug")))
        )


async def test_process_start_maps_windows_workdirs(fake_accessor) -> None:
    """Background processes accept the native workspace spelling as workdir."""
    from apps.harness.access.guest import WINDOWS_GUEST

    fake_accessor.guest = WINDOWS_GUEST
    await ProcessStartTool().execute(
        {"command": "npm start", "name": "web", "workdir": "C:\\workspace\\web"},
        _ctx(fake_accessor),
    )
    assert [p["workdir"] for p in fake_accessor.processes.values()] == [
        "/workspace/web"
    ]
    with pytest.raises(ToolError, match="Invalid workdir"):
        await ProcessStartTool().execute(
            {"command": "npm start", "name": "web", "workdir": "D:\\web"},
            _ctx(fake_accessor),
        )


class PreviewAccessor(FakeAccessor):
    """A workspace whose persistent processes have web previews."""

    async def process_start(self, launch: BackgroundProcessLaunch):
        record = await super().process_start(launch)
        if record["kind"] == "persistent":
            record["preview_url"] = "https://k3x7.preview.test/"
            self.processes[record["process_id"]]["preview_url"] = record["preview_url"]
        return record


async def test_web_apps_for_the_user_report_their_preview_url() -> None:
    """With previews on, process_start(for_user=true) names the preview."""
    accessor = PreviewAccessor()
    result = await ProcessStartTool().execute(
        {"command": "npm run dev", "name": "web", "for_user": True}, _ctx(accessor)
    )
    assert "Web preview for the user" in result.output
    assert "https://k3x7.preview.test/" in result.output
    assert result.metadata["preview_url"] == "https://k3x7.preview.test/"
    listed = await ProcessListTool().execute({}, _ctx(accessor))
    assert "preview=https://k3x7.preview.test/" in listed.output
    work = await ProcessStartTool().execute(
        {"command": "pytest -x", "name": "tests"}, _ctx(accessor)
    )
    assert "preview" not in work.output.lower()
    assert work.metadata["preview_url"] is None


def test_process_start_tells_agents_how_web_apps_reach_the_user() -> None:
    description = ProcessStartTool().description
    # The preview behaves like a browser in the workspace: every server the
    # app needs is started, and pages reach them on localhost as they are.
    for rule in ("browser in the workspace", "every server", "localhost"):
        assert rule in description
    for gone in ("one port", "relative URLs", "X-Forwarded-Host"):
        assert gone not in description


@dataclass
class FakeWorkdirLogins:
    """The test-login file of a working directory's repository."""

    found: TestLoginFile | Exception
    workdirs: list[str] = field(default_factory=list[str])

    async def for_workdir(self, shell: LookupShell, workdir: str) -> TestLoginFile:
        self.workdirs.append(workdir)
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


_APP = "/workspace/app"
_VALID = TestLoginFile(
    _APP, (TestLogin("Admin", "http://localhost:5173", "a", "b"),), (), True
)


async def _start(finder: FakeWorkdirLogins, accessor: FakeAccessor, **args: object):
    return await ProcessStartTool(finder).execute(
        {"command": "npm run dev", "name": "web", "workdir": _APP, **args},
        _ctx(accessor),
    )


async def test_a_new_preview_tells_the_agent_where_test_logins_go() -> None:
    finder = FakeWorkdirLogins(TestLoginFile(_APP))
    accessor = PreviewAccessor()

    first = await _start(finder, accessor, for_user=True)
    again = await _start(finder, accessor, for_user=True)

    assert first.output.endswith(
        "If the app has a login, keep its test accounts in "
        "/workspace/app/.opencuria/test-logins.json as "
        '{"version":1,"logins":[{"name","origin":"http://localhost:<port>",'
        '"username","password"}]} so the user can fill them into the preview.'
    )
    # A restart is no new preview: the hint is not repeated.
    assert "test-logins.json" not in again.output
    assert finder.workdirs == [_APP, _APP]


async def test_an_invalid_file_is_reported_instead_on_every_start() -> None:
    errors = tuple(f"Login {i}: name is missing" for i in range(1, 6))
    finder = FakeWorkdirLogins(TestLoginFile(_APP, (), errors, True))
    accessor = PreviewAccessor()

    await _start(finder, accessor, for_user=True)
    result = await _start(finder, accessor, for_user=True)

    assert result.output.endswith(
        " /workspace/app/.opencuria/test-logins.json is invalid: "
        "Login 1: name is missing; Login 2: name is missing; "
        "Login 3: name is missing; 2 more."
    )


@pytest.mark.parametrize(
    ("finder", "accessor", "args"),
    [
        # A valid file: nothing more to say.
        (FakeWorkdirLogins(_VALID), PreviewAccessor(), {"for_user": True}),
        # The lookup is best effort.
        (
            FakeWorkdirLogins(RuntimeError("lookup failed")),
            PreviewAccessor(),
            {"for_user": True},
        ),
        # Work processes and apps without a preview get no hint.
        (FakeWorkdirLogins(TestLoginFile(_APP)), PreviewAccessor(), {}),
        (FakeWorkdirLogins(TestLoginFile(_APP)), FakeAccessor(), {"for_user": True}),
    ],
)
async def test_no_hint_without_a_new_preview_lacking_a_valid_file(
    finder: FakeWorkdirLogins, accessor: FakeAccessor, args: dict[str, object]
) -> None:
    result = await _start(finder, accessor, **args)

    assert "test-logins" not in result.output
    assert result.output.endswith(
        "Logs: read /workspace/.opencuria/processes/proc-1.log."
    )


def test_test_logins_add_nothing_to_the_tool_description() -> None:
    assert "login" not in ProcessStartTool().description.lower()

"""Tests for the tools, plugin servers and shared options of one admitted turn."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from structlog.testing import capture_logs
from typing_extensions import override

from apps.harness import tools as harness_tools
from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.environment import ExecutionEnvironmentAccessor
from apps.harness.access.guest import LINUX_GUEST, WINDOWS_GUEST, GuestPlatform
from apps.harness.agent_settings.service import (
    ComputerUseConfigService,
    ComputerUseSettings,
)
from apps.harness.browser.secrets import WorkspaceLoginSecrets
from apps.harness.contracts.handover import PauseGate
from apps.harness.interactions.service import InteractionService
from apps.harness.mcp_client.discovery import McpServerHealthError
from apps.harness.mcp_client.reload import PluginReloader, PluginSource
from apps.harness.mcp_client.runtime import McpRuntime, RunScope
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.runs import turn_setup
from apps.harness.runs.state import AdmittedTurn
from apps.harness.runs.turn_setup import TurnSetup
from apps.harness.tools.base import ToolRegistry
from apps.harness.tools.skill import SkillCatalog
from apps.plugins.services.runtime_snapshot import (
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)
from apps.runners.services.workspace_plugin_runtime import (
    WorkspacePluginRuntimeService,
)
from tests.apps.harness.support.fakes import FakeAccessor
from tests.support.rendered_logs import SECRET

ORG = uuid.UUID(int=7)
NO_SCOPE = RunScope()
SETTINGS: ComputerUseSettings = {
    "max_steps": 7,
    "enable_recording": True,
    "screenshot_max_dimension": 1024,
}


def _turn(*, mode: str = "build") -> AdmittedTurn:
    session = HarnessSession(id=uuid.uuid4(), workspace_id=uuid.uuid4(), mode=mode)
    return {
        "session": session,
        "prompt": "go",
        "history": [],
        "assistant": HarnessMessage(id=uuid.uuid4(), session=session),
        "organization_id": ORG,
        "depth": 1,
        "max_depth": 3,
    }


class PluginRuntime(WorkspacePluginRuntimeService):
    """Records which workspace and organization the run's plugins come from."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, tuple[uuid.UUID, ...]]] = []

    @override
    def fingerprint(self, workspace_id: uuid.UUID) -> str:
        self.calls.append(("fingerprint", (workspace_id,)))
        return "fp-1"

    #: Whether the workspace has website logins attached.
    logins = False

    @override
    def browser_logins(self, workspace_id: uuid.UUID) -> bool:
        self.calls.append(("browser_logins", (workspace_id,)))
        return self.logins

    @override
    def prepare(
        self, workspace_id: uuid.UUID, organization_id: uuid.UUID
    ) -> PreparedPluginRuntime:
        self.calls.append(("prepare", (workspace_id, organization_id)))
        return _prepared(workspace_id)


def _prepared(workspace_id: uuid.UUID) -> PreparedPluginRuntime:
    return PreparedPluginRuntime(
        snapshot=WorkspacePluginSnapshot(
            workspace_id=workspace_id, organization_id=ORG, plugins=()
        ),
        plaintexts={},
    )


def _setup(agent: str = "build", *, mode: str = "build") -> TurnSetup:
    return TurnSetup(
        turn=_turn(mode=mode),
        agent_name=agent,
        computer_options=SETTINGS.copy(),
        plugin_runtime=PluginRuntime(),
    )


async def _drop(_event: str, _data: dict[str, Any], _workspace_id: str) -> None:
    return None


class Interactions(InteractionService):
    """Answers gates at once and records what the engine asked."""

    def __init__(self) -> None:
        super().__init__(emit=_drop, is_running=lambda _session_id: False)
        self.asked: list[
            tuple[str, HarnessSession, HarnessMessage, dict[str, Any]]
        ] = []

    @override
    async def request_permission(
        self, session: HarnessSession, assistant: HarnessMessage, **kwargs: object
    ) -> str:
        self.asked.append(("permission", session, assistant, kwargs))
        return "allow"

    @override
    async def ask_question(
        self, session: HarnessSession, assistant: HarnessMessage, **kwargs: object
    ) -> list[Any]:
        self.asked.append(("question", session, assistant, kwargs))
        return [["yes"]]


async def test_gate_callbacks_ask_for_the_bound_turn() -> None:
    interactions = Interactions()
    turn = _turn()
    pause = PauseGate()
    gates = turn_setup.gate_callbacks(
        interactions, turn["session"], turn["assistant"], pause
    )

    assert await gates.on_permission(tool="bash", action="ls") == "allow"
    answers = await gates.on_question(
        call_id="c1", questions=[{"q": "?"}], repeated=True
    )
    assert answers == [["yes"]]
    assert interactions.asked == [
        (
            "permission",
            turn["session"],
            turn["assistant"],
            {"tool": "bash", "action": "ls", "pause": pause, "repeated": False},
        ),
        (
            "question",
            turn["session"],
            turn["assistant"],
            {
                "call_id": "c1",
                "questions": [{"q": "?"}],
                "pause": pause,
                "repeated": True,
            },
        ),
    ]


@pytest.mark.parametrize(("agent", "max_steps"), [("computeruse", 7), ("build", None)])
def test_turn_scope_bounds_only_computer_use_steps(agent, max_steps) -> None:
    turn = _turn()
    history = turn["history"]

    scope = turn_setup.turn_scope(turn, agent, SETTINGS.copy())

    assert scope == {
        "max_steps": max_steps,
        "depth": 1,
        "max_depth": 3,
        "history": history,
        "session_id": str(turn["session"].id),
        "workspace_id": str(turn["session"].workspace_id),
        "organization_id": str(ORG),
    }
    assert scope["history"] is history


def test_turn_setup_names_its_run_by_session_turn_and_workspace() -> None:
    setup = _setup()

    assert setup.session_id == str(setup.turn["session"].id)
    assert setup.turn_id == str(setup.turn["assistant"].id)
    assert setup.workspace_id == setup.turn["session"].workspace_id


class WindowsAccessor(FakeAccessor):
    guest = WINDOWS_GUEST


@pytest.mark.django_db(transaction=True)
async def test_base_tools_match_the_guest_and_read_the_organization_settings(
    organization, monkeypatch
) -> None:
    guests: list[GuestPlatform] = []
    real_registry = harness_tools.default_tool_registry

    def registry(guest: GuestPlatform = LINUX_GUEST) -> ToolRegistry:
        guests.append(guest)
        return real_registry(guest)

    monkeypatch.setattr(harness_tools, "default_tool_registry", registry)

    workspace_id = uuid.uuid4()
    tools, defaults = await turn_setup.base_tools(None, organization.id, workspace_id)
    assert "bash" in tools.names()
    assert defaults == ComputerUseConfigService.DEFAULTS
    # Tool results never show what website logins filled into the browser.
    assert isinstance(tools.secrets, WorkspaceLoginSecrets)
    assert tools.secrets.workspace_id == workspace_id

    ComputerUseConfigService().save_config(organization.id, {"max_steps": 7})
    _tools, saved = await turn_setup.base_tools(
        WindowsAccessor(), organization.id, workspace_id
    )
    assert saved["max_steps"] == 7
    assert guests == [LINUX_GUEST, WINDOWS_GUEST]


class RecordingRuntime(McpRuntime):
    """Records the run it is set up for instead of opening servers."""

    def __init__(self, *, skipped: list[dict[str, str]] | None = None) -> None:
        super().__init__()
        self.skipped = list(skipped or [])
        self.events: list[str] = []
        self.scope = RunScope()
        self.core_tool_names: list[str] | None = None
        self.prepared: PreparedPluginRuntime | None = None
        self.registry: ToolRegistry | None = None
        self.computer_use_error: Exception | None = None
        self.close_error: BaseException | None = None
        self.close_started = asyncio.Event()
        self.release_close: asyncio.Event | None = None
        self.run_access: ExecutionEnvironmentAccessor | None = None

    @override
    async def setup(
        self,
        prepared: PreparedPluginRuntime,
        accessor: WorkspaceAccessor,
        scope: RunScope = NO_SCOPE,
        *,
        core_tool_names: list[str] | None = None,
    ) -> None:
        self.events.append("setup")
        self.prepared = prepared
        self.scope = scope
        self.core_tool_names = core_tool_names

    @override
    def register_tools(self, registry: ToolRegistry) -> list[str]:
        self.events.append("register")
        self.registry = registry
        return []

    @override
    async def execution_accessor(
        self, accessor: WorkspaceAccessor
    ) -> ExecutionEnvironmentAccessor:
        self.events.append("execution_accessor")
        self.run_access = ExecutionEnvironmentAccessor(accessor, {"DISPLAY": ":9"})
        return self.run_access

    @override
    def require_computer_use(self) -> None:
        self.events.append("require_computer_use")
        if self.computer_use_error is not None:
            raise self.computer_use_error

    @override
    async def aclose(self) -> None:
        self.events.append("runtime.aclose")
        self.close_started.set()
        if self.release_close is not None:
            await self.release_close.wait()
        if self.close_error is not None:
            raise self.close_error


async def test_connect_mcp_opens_the_turn_and_returns_its_execution_access() -> None:
    setup = _setup(mode="plan")
    runtime = RecordingRuntime()
    tools = harness_tools.default_tool_registry()
    prepared = _prepared(setup.workspace_id)

    with capture_logs() as logs:
        run_access = await turn_setup.connect_mcp(
            runtime, setup, FakeAccessor(), tools, prepared
        )

    assert runtime.events == ["setup", "register", "execution_accessor"]
    assert runtime.prepared is prepared
    assert runtime.core_tool_names == tools.names()
    assert runtime.scope == RunScope(
        session_id=setup.session_id,
        turn_id=setup.turn_id,
        runtime_options=dict(SETTINGS),
        mode="plan",
        owner_id=setup.turn_id,
    )
    assert runtime.registry is tools
    assert run_access is runtime.run_access
    assert logs == []


async def test_connect_mcp_offers_browser_login_when_logins_are_attached() -> None:
    setup = _setup()
    plugins = setup.plugin_runtime
    assert isinstance(plugins, PluginRuntime)
    plugins.logins = True
    runtime = RecordingRuntime()

    await turn_setup.connect_mcp(
        runtime,
        setup,
        FakeAccessor(),
        harness_tools.default_tool_registry(),
        _prepared(setup.workspace_id),
    )

    assert runtime.scope.browser_logins is True
    assert ("browser_logins", (setup.workspace_id,)) in plugins.calls


@pytest.mark.parametrize(("user_id", "scoped"), [(42, "42"), (None, "")])
async def test_connect_mcp_scopes_the_run_to_the_member_who_started_it(
    user_id: int | None, scoped: str
) -> None:
    """OpenCuria's own tools act for the run's member; system runs for the owner."""
    setup = TurnSetup(
        turn=_turn(),
        agent_name="build",
        computer_options=SETTINGS.copy(),
        plugin_runtime=PluginRuntime(),
        user_id=user_id,
    )
    runtime = RecordingRuntime()

    await turn_setup.connect_mcp(
        runtime,
        setup,
        FakeAccessor(),
        harness_tools.default_tool_registry(),
        _prepared(setup.workspace_id),
    )

    assert runtime.scope.user_id == scoped


async def test_connect_mcp_requires_computer_use_only_for_its_specialist() -> None:
    runtime = RecordingRuntime()
    runtime.computer_use_error = McpServerHealthError("Computer Use is unavailable")

    with pytest.raises(McpServerHealthError):
        await turn_setup.connect_mcp(
            runtime,
            _setup("computeruse"),
            FakeAccessor(),
            ToolRegistry(),
            _prepared(uuid.uuid4()),
        )
    assert runtime.events[-1] == "require_computer_use"

    other = RecordingRuntime()
    other.computer_use_error = McpServerHealthError("Computer Use is unavailable")
    await turn_setup.connect_mcp(
        other, _setup("build"), FakeAccessor(), ToolRegistry(), _prepared(ORG)
    )
    assert "require_computer_use" not in other.events


async def test_connect_mcp_reports_skipped_servers_without_their_notes() -> None:
    skipped = [
        {
            "plugin": "dev",
            "server": "github",
            "error": f"RuntimeError: skipped ({SECRET})",
            "error_type": "RuntimeError",
        }
    ]
    setup = _setup()

    with capture_logs() as logs:
        await turn_setup.connect_mcp(
            RecordingRuntime(skipped=skipped),
            setup,
            FakeAccessor(),
            ToolRegistry(),
            _prepared(ORG),
        )

    assert logs == [
        {
            "event": "mcp_discovery_health",
            "log_level": "warning",
            "session_id": setup.session_id,
            "skipped": [
                {"plugin": "dev", "server": "github", "error_type": "RuntimeError"}
            ],
        }
    ]


async def test_plugin_reloader_reads_the_turns_workspace_and_organization() -> None:
    setup = _setup()
    runtime = RecordingRuntime()
    tools = ToolRegistry()
    accessor = FakeAccessor()
    catalog = SkillCatalog()

    reloader = turn_setup.plugin_reloader(setup, runtime, tools, accessor, catalog)
    await reloader.prime()
    prepared = reloader._source.prepare()

    plugins = setup.plugin_runtime
    assert isinstance(plugins, PluginRuntime)
    assert plugins.calls == [
        ("fingerprint", (setup.workspace_id,)),
        ("prepare", (setup.workspace_id, ORG)),
    ]
    assert prepared.snapshot.workspace_id == setup.workspace_id
    assert reloader.runtime is runtime
    assert reloader.registry is tools
    assert reloader.accessor is accessor
    assert reloader.catalog is catalog


class Reloader(PluginReloader):
    def __init__(self, events: list[str]) -> None:
        super().__init__(
            PluginSource(fingerprint=lambda: "", prepare=lambda: _prepared(ORG)),
            McpRuntime(),
            ToolRegistry(),
            FakeAccessor(),
        )
        self.events = events

    @override
    async def aclose(self) -> None:
        self.events.append("reloader.aclose")


def _finisher(
    runtime: RecordingRuntime, error: BaseException | None = None
) -> Callable[[], Awaitable[None]]:
    async def finish_recordings() -> None:
        runtime.events.append("finish_recordings")
        if error is not None:
            raise error

    return finish_recordings


async def test_close_mcp_finishes_recordings_then_closes_reloader_and_runtime() -> None:
    runtime = RecordingRuntime()

    with capture_logs() as logs:
        clean = await turn_setup.close_mcp(
            runtime, Reloader(runtime.events), _finisher(runtime), "s-1"
        )

    assert clean is True
    assert runtime.events == ["finish_recordings", "reloader.aclose", "runtime.aclose"]
    assert logs == []

    without_reloader = RecordingRuntime()
    assert await turn_setup.close_mcp(
        without_reloader, None, _finisher(without_reloader), "s-1"
    )
    assert without_reloader.events == ["finish_recordings", "runtime.aclose"]


async def test_close_mcp_closes_servers_after_a_failed_recording_finish() -> None:
    runtime = RecordingRuntime()

    with capture_logs() as logs:
        clean = await turn_setup.close_mcp(
            runtime,
            Reloader(runtime.events),
            _finisher(runtime, RuntimeError("recording lost")),
            "s-1",
        )

    assert clean is False
    assert runtime.events == ["finish_recordings", "reloader.aclose", "runtime.aclose"]
    assert [(log["event"], log["session_id"]) for log in logs] == [
        ("mcp_runtime_close_failed", "s-1")
    ]


async def test_close_mcp_reports_an_interrupted_close_as_unclean() -> None:
    runtime = RecordingRuntime()
    runtime.close_error = asyncio.CancelledError()

    with capture_logs() as logs:
        clean = await turn_setup.close_mcp(runtime, None, _finisher(runtime), "s-1")

    assert clean is False
    assert [(log["event"], log["session_id"]) for log in logs] == [
        ("mcp_runtime_close_interrupted", "s-1")
    ]


async def test_close_mcp_lets_a_cancellation_of_the_closing_task_through() -> None:
    runtime = RecordingRuntime()
    runtime.release_close = asyncio.Event()
    closing = asyncio.create_task(
        turn_setup.close_mcp(runtime, None, _finisher(runtime), "s-1")
    )
    await runtime.close_started.wait()

    closing.cancel()

    with pytest.raises(asyncio.CancelledError):
        await closing
    assert runtime.events == ["finish_recordings", "runtime.aclose"]

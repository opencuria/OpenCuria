"""Tests for Codex managed tool dispatch, its policy and the thread tool plan."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from pydantic import BaseModel
from typing_extensions import override

from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.handover import (
    SKIPPED_CALL_OUTPUT,
    PauseGate,
    PauseLevel,
)
from apps.harness.engines.codex.carry import PutOffCall
from apps.harness.engines.codex.tools import (
    ManagedToolInvoker,
    ToolCallScope,
    is_extension_tool,
    plan_tools,
)
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.scopes import permission_scope_matches
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import Tool, ToolContext, ToolError, ToolResult
from apps.harness.tools.invocation import AuthorizedToolDispatcher, PermissionAsk
from tests.apps.harness.engines.codex.codex_fixtures import (
    drop_event,
)
from tests.apps.harness.support.fakes import FakeAccessor


async def test_stable_ceiling_dispatch_uses_live_role_depth_and_policy() -> None:
    """Stored primary signatures cannot bypass role, depth or global decisions."""
    invoker = ManagedToolInvoker(default_tool_registry(), FakeAccessor(), drop_event)
    opts = RunOptions()
    signatures = invoker.schemas()
    assert issubclass(HarnessRunner, AuthorizedToolDispatcher)
    allowed = {x["name"] for x in signatures}
    requests = []

    async def permission(**kwargs):
        requests.append(kwargs)
        return "deny"

    opts.on_permission = permission
    result = await invoker.invoke(
        {
            "tool": "write",
            "callId": "primary-plan",
            "arguments": {"path": "/workspace/a", "content": "x"},
        },
        ToolCallScope(
            agent=get_agent("build"),
            mode="plan",
            opts=opts,
            model="model",
            allowed=allowed,
        ),
    )
    assert result["success"] is False
    assert requests == []
    # Default general policy must stay YOLO even beneath a plan parent.
    assert (
        invoker._decide(get_agent("general"), "write", "/workspace/a", "plan")
        == "allow"
    )
    opts.depth, opts.max_depth = 1, 1
    opts.run_subagent = permission
    for name, args in [("task", {}), ("todowrite", {})]:
        result = await invoker.invoke(
            {"tool": name, "callId": name, "arguments": args},
            ToolCallScope(
                agent=get_agent("general"),
                mode="plan",
                opts=opts,
                model="model",
                allowed=allowed,
            ),
        )
        assert result["success"] is False
    invoker.evaluator = PermissionEvaluator(global_rules={"read": "deny"})
    result = await invoker.invoke(
        {"tool": "read", "callId": "global", "arguments": {"path": "/workspace/a"}},
        ToolCallScope(
            agent=get_agent("build"),
            mode="build",
            opts=opts,
            model="model",
            allowed=allowed,
        ),
    )
    assert result["success"] is False


async def test_permission_secret_projection_keeps_exact_action_scope() -> None:
    """Refresh-aware secrets are removed before callbacks but identity stays exact."""
    secrets = ["current-private-token"]
    invoker = ManagedToolInvoker(
        default_tool_registry(),
        FakeAccessor(),
        drop_event,
        secrets=lambda: secrets,
    )
    requests = []

    async def permission(**kwargs):
        requests.append(kwargs)
        return "once"

    opts = RunOptions(on_permission=permission)
    for secret in [secrets[0], "refreshed-private-token"]:
        secrets.append(secret)
        action = f"echo {secret}"
        assert await invoker._resolve_ask(
            PermissionAsk("bash", action, action, "call"), opts
        )
    assert len(requests) == 2
    assert not any(secret in str(requests) for secret in secrets)
    assert requests[0]["action"] == requests[1]["action"]
    assert not permission_scope_matches(
        requests[0]["permission_action"],
        requests[1]["permission_action"],
    )


async def test_explore_never_exposes_duplicate_managed_bash() -> None:
    """Even a forced allowed name cannot execute duplicate managed shell tools."""
    from apps.harness.access.base import ExecResult

    class ReadAccessor(FakeAccessor):
        @override
        async def exec_wait(
            self,
            command: list[str] | str,
            workdir: str = "/workspace",
            env: dict[str, str] | None = None,
            timeout: float | None = None,
        ) -> ExecResult:
            assert command == "ls /workspace"
            return ExecResult(exit_code=0, stdout="source.py\n", stderr="")

    invoker = ManagedToolInvoker(default_tool_registry(), ReadAccessor(), drop_event)
    result = await invoker.invoke(
        {
            "tool": "bash",
            "callId": "safe-shell",
            "arguments": {"command": "ls /workspace"},
        },
        ToolCallScope(
            agent=get_agent("explore"),
            mode="plan",
            opts=RunOptions(),
            model="model",
            allowed={"bash"},
        ),
    )
    assert result["success"] is False
    assert "not authorized" in str(result)


async def test_explore_denies_delegation_and_unsafe_shell_even_if_forced():
    events = []

    async def emit(event):
        events.append(event)

    invoker = ManagedToolInvoker(default_tool_registry(), FakeAccessor(), emit)
    opts = RunOptions(session_id=str(uuid.uuid4()))
    for index, (name, args) in enumerate(
        [
            (
                "task",
                {"description": "write", "prompt": "write", "subagent_type": "general"},
            ),
            ("bash", {"command": "printf destructive > /workspace/source.py"}),
            ("process_start", {"command": "touch source.py", "name": "bad"}),
        ]
    ):
        result = await invoker.invoke(
            {"tool": name, "callId": str(index), "arguments": args},
            ToolCallScope(
                agent=get_agent("explore"),
                mode="build",
                opts=opts,
                model="openrouter/test/model",
                allowed={name},
            ),
        )
        assert result["success"] is False
    assert all(e["type"] == "tool_error" for e in events)


class NoteArgs(BaseModel):
    text: str = ""


class NoteTool(Tool[NoteArgs]):
    """A managed extension tool that records what it was asked to note."""

    name = "mcp_notes_add"
    permission_key = "mcp_notes_add"
    description = "Add a note."
    args_schema = NoteArgs

    def __init__(self, answer: ToolResult | ToolError | None = None) -> None:
        self.notes: list[str] = []
        self.answer = answer or ToolResult(output="noted")

    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        self.notes.append(self.coerce_args(args).text)
        if isinstance(self.answer, ToolError):
            raise self.answer
        return self.answer


class Events:
    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []

    async def __call__(self, event: dict[str, Any]) -> None:
        self.seen.append(event)


def _invoker(tool: NoteTool, events: Events) -> ManagedToolInvoker:
    registry = default_tool_registry()
    registry.register(tool)
    return ManagedToolInvoker(registry, FakeAccessor(), events)


def _scope(**overrides: Any) -> ToolCallScope:
    values: dict[str, Any] = {
        "agent": get_agent("build"),
        "mode": "build",
        "opts": RunOptions(session_id="s", workspace_id="w"),
        "model": "chatgpt/gpt-6.1-sol",
        "allowed": {NoteTool.name},
    }
    values.update(overrides)
    return ToolCallScope(**values)


def _call(call_id: str = "c1", **extra: Any) -> dict[str, Any]:
    return {
        "tool": NoteTool.name,
        "callId": call_id,
        "arguments": {"text": "remember"},
        **extra,
    }


def test_only_the_integration_surface_is_an_extension() -> None:
    registry = default_tool_registry()
    registry.register(NoteTool())
    assert is_extension_tool(registry.get("question"))
    assert is_extension_tool(registry.get("todowrite"))
    assert is_extension_tool(registry.get(NoteTool.name))
    assert not is_extension_tool(registry.get("bash"))
    assert not is_extension_tool(registry.get("read"))


def test_browser_login_reaches_codex_but_never_explore_agents() -> None:
    from apps.harness.computer_use.desktop import AgentDesktop
    from apps.harness.permissions.vocabulary import EXPLORE_DENIED_REGISTRY_TOOLS
    from apps.harness.tools.base import ToolRegistry
    from apps.harness.tools.browser_login import BrowserLoginTool, LoginRun
    from tests.apps.harness.support.fakes import FakeAccessor

    registry = ToolRegistry()
    registry.register(
        BrowserLoginTool(AgentDesktop(FakeAccessor(), "owner"), LoginRun("", ""))
    )
    assert is_extension_tool(registry.get("browser_login"))
    assert "browser_login" in EXPLORE_DENIED_REGISTRY_TOOLS


@pytest.mark.parametrize(
    ("name", "key"), [("mcp_notes_add", "notes"), ("notes", "mcp_notes_add")]
)
def test_mcp_tools_are_extensions_by_name_or_permission_key(
    monkeypatch, name, key
) -> None:
    monkeypatch.setattr(NoteTool, "name", name)
    monkeypatch.setattr(NoteTool, "permission_key", key)
    registry = default_tool_registry()
    registry.register(NoteTool())
    assert is_extension_tool(registry.get(name))


async def test_an_authorized_call_runs_once() -> None:
    tool, events = NoteTool(), Events()
    invoker = _invoker(tool, events)
    result = await invoker.invoke(_call(), _scope())
    assert result == {
        "contentItems": [{"type": "inputText", "text": "noted"}],
        "success": True,
    }
    assert tool.notes == ["remember"]
    assert events.seen[0] == {
        "type": "tool_queued",
        "step": 1,
        "call_id": "c1",
        "tool": NoteTool.name,
        "arguments": '{"text": "remember"}',
    }
    again = await invoker.invoke(_call(), _scope())
    assert again["success"] is False
    assert "Duplicate tool request rejected" in again["contentItems"][0]["text"]
    assert tool.notes == ["remember"]


@pytest.mark.parametrize(
    ("call", "scope"),
    [
        (_call(callId=""), {}),
        (_call(), {"allowed": set()}),
        (_call(namespace="other"), {}),
        (_call(arguments=["remember"]), {}),
        ({**_call(), "tool": "bash"}, {"allowed": {"bash"}}),
    ],
    ids=["no-call-id", "not-in-thread", "namespaced", "non-object", "not-extension"],
)
async def test_unauthorized_calls_are_refused_visibly(call, scope) -> None:
    tool, events = NoteTool(), Events()
    result = await _invoker(tool, events).invoke(call, _scope(**scope))
    assert result["success"] is False
    assert tool.notes == []
    assert [event["type"] for event in events.seen] == ["tool_error"]
    assert events.seen[0]["error"] == "Tool is not authorized in the current run"


async def test_oversized_arguments_are_refused() -> None:
    invoker = _invoker(NoteTool(), Events())
    with pytest.raises(ValueError, match="arguments exceed limit"):
        await invoker.invoke(_call(arguments={"text": "x" * 256 * 1024}), _scope())


async def test_failed_tools_and_unconvertible_content_report_failure() -> None:
    failed = NoteTool(ToolError("note store unavailable"))
    result = await _invoker(failed, Events()).invoke(_call(), _scope())
    assert result["success"] is False
    remote = {"type": "image_url", "image_url": {"url": "https://example.test/i"}}
    broken = NoteTool(ToolResult(output="", content=[remote]))
    result = await _invoker(broken, Events()).invoke(_call(), _scope())
    assert result["success"] is False
    assert result["contentItems"] == [
        {"type": "inputText", "text": result["contentItems"][0]["text"]}
    ]
    assert "data URL" in result["contentItems"][0]["text"]
    assert broken.notes == ["remember"]


@pytest.mark.parametrize(
    ("agent", "mode", "expected"),
    [("plan", "build", "ask"), ("build", "plan", "ask"), ("build", "build", "allow")],
)
def test_primary_plan_edits_stay_gated(agent, mode, expected) -> None:
    invoker = _invoker(NoteTool(), Events())
    invoker.evaluator = PermissionEvaluator(global_rules={"*": "allow"})
    decision = invoker._decide(get_agent(agent), "write", "/workspace/a", mode)
    assert decision == expected
    assert invoker._decide(get_agent(agent), "read", "/workspace/a", mode) == "allow"


@pytest.mark.parametrize(
    ("rule", "answer", "expected", "asked"),
    [
        ("allow", "reject", True, False),
        ("deny", "once", False, False),
        ("ask", "once", True, True),
        ("ask", "reject", False, True),
    ],
)
async def test_media_reads_follow_the_read_policy(
    rule, answer, expected, asked
) -> None:
    requests: list[dict[str, Any]] = []

    async def permission(**kwargs: Any) -> str:
        requests.append(kwargs)
        return answer

    invoker = _invoker(NoteTool(), Events())
    invoker.evaluator = PermissionEvaluator(global_rules={"read": rule})
    opts = RunOptions(session_id="s", on_permission=permission)
    allowed = await invoker.authorize_read(
        get_agent("build"), "/workspace/a.png", "build", opts
    )
    assert allowed is expected
    assert bool(requests) is asked


async def test_abandoned_calls_are_closed_with_an_error() -> None:
    events = Events()
    invoker = _invoker(NoteTool(), events)
    await invoker._send({"type": "tool_queued", "call_id": "open", "tool": "bash"})
    await invoker._send({"type": "tool_queued", "call_id": "done", "tool": "read"})
    await invoker._send({"type": "tool_completed", "call_id": "done"})
    await invoker.finish_abandoned()
    assert events.seen[-1] == {
        "type": "tool_error",
        "step": 1,
        "call_id": "open",
        "tool": "bash",
        "error": "Codex run ended before tool completion",
    }
    assert invoker.active == {}


PUT_OFF = PutOffCall(
    "first", NoteTool.name, {"text": "remember"}, "Note", asked=True, approved=True
)


async def test_a_call_from_another_worker_goes_on_under_its_id_once() -> None:
    """What the user decided counts for that call, not for the next one like it."""
    tool, events = NoteTool(), Events()
    invoker = _invoker(tool, events)
    invoker.begin_turn([PUT_OFF])
    asked: list[dict[str, Any]] = []

    async def permission(**kwargs: Any) -> str:
        asked.append(kwargs)
        return "deny"

    invoker.evaluator = PermissionEvaluator(global_rules={"mcp_notes_add": "ask"})
    scope = _scope(opts=RunOptions(session_id="s", on_permission=permission))
    first = await invoker.invoke(_call("new-1"), scope)
    assert (first["success"], asked) == (True, [])
    assert [(e["type"], e["call_id"]) for e in events.seen] == [
        ("tool_started", "first"),
        ("tool_completed", "first"),
    ]
    second = await invoker.invoke(_call("new-2"), scope)
    assert (second["success"], len(asked)) == (False, 1)
    assert tool.notes == ["remember"]
    await invoker.finish_skipped()
    assert events.seen[-1]["type"] == "tool_error"


@pytest.mark.parametrize(
    "call",
    [
        _call("new", arguments={"text": "remember "}),
        _call("new", arguments={"text": "remember", "more": None}),
        _call("new", agentScope="codex:child:turn"),
    ],
    ids=["other text", "more arguments", "a subagent"],
)
async def test_a_different_call_asks_again(call) -> None:
    tool, events = NoteTool(), Events()
    invoker = _invoker(tool, events)
    invoker.begin_turn([PUT_OFF])
    await invoker.invoke(call, _scope())
    assert events.seen[0]["type"] == "tool_queued"
    assert events.seen[0]["call_id"] == "new"
    # The model did not come back to the first one, which is no failure.
    await invoker.finish_skipped()
    assert events.seen[-1] == {
        "type": "tool_completed",
        "step": 1,
        "call_id": "first",
        "tool": NoteTool.name,
        "output": SKIPPED_CALL_OUTPUT,
        "attachments": [],
    }
    assert invoker.active == {}
    await invoker.finish_abandoned()
    assert events.seen[-1]["type"] == "tool_completed"


async def test_a_put_off_call_that_is_not_allowed_any_more_ends_under_its_id() -> None:
    events = Events()
    invoker = _invoker(NoteTool(), events)
    invoker.begin_turn([PUT_OFF])
    result = await invoker.invoke(_call("new"), _scope(allowed=set()))
    assert result["success"] is False
    assert [(e["type"], e["call_id"]) for e in events.seen] == [("tool_error", "first")]
    assert invoker.active == {}


async def test_a_turn_that_leaves_puts_its_calls_off_and_answers_none() -> None:
    """An answer would reach a model that is interrupted a moment later."""
    tool, events, gate = NoteTool(), Events(), PauseGate()
    invoker = _invoker(tool, events)
    invoker.evaluator = PermissionEvaluator(global_rules={"mcp_notes_add": "ask"})
    asked = asyncio.Event()

    async def permission(**_kwargs: Any) -> str:
        asked.set()
        await gate.rest(asyncio.Event().wait(), for_user=True)
        return "once"

    opts = RunOptions(session_id="s", on_permission=permission, pause=gate)
    waiting = asyncio.create_task(invoker.invoke(_call(), _scope(opts=opts)))
    await asyncio.wait_for(asked.wait(), 5)
    await asyncio.sleep(0.05)
    gate.request(PauseLevel.WAITING)
    assert gate.leaving
    await asyncio.wait_for(invoker.hand_in(), 5)
    late = asyncio.create_task(invoker.invoke(_call("late"), _scope(opts=opts)))
    await asyncio.wait({waiting, late}, timeout=0.1)
    assert not waiting.done()
    assert not late.done()
    assert invoker.put_off == [
        PutOffCall("c1", NoteTool.name, {"text": "remember"}, asked=True)
    ]
    assert tool.notes == []
    assert [e["call_id"] for e in events.seen] == ["c1"]
    for call in (waiting, late):
        call.cancel()
    await asyncio.gather(waiting, late, return_exceptions=True)


class RelayTool(NoteTool):
    """An MCP server tool Codex reaches through its native relay."""

    name = "mcp_git_status"
    permission_key = "mcp_git_status"
    native_mcp_server = "git"
    original_name = "status"
    annotations: dict[str, Any] | None = {"readOnlyHint": True}
    omit_tools_from = ("code_mode",)


def _plan(*, engine_state: dict[str, Any] | None = None, resumed: bool = False):
    registry = default_tool_registry()
    registry.register(NoteTool())
    registry.register(RelayTool())
    schemas = ManagedToolInvoker(registry, FakeAccessor(), Events()).schemas()
    return plan_tools(
        registry,
        schemas,
        engine_state=engine_state or {},
        resumed=resumed,
        session_id="s",
    ), schemas


def test_relay_tools_are_served_by_their_native_server() -> None:
    plan, schemas = _plan()
    assert RelayTool.name not in plan.thread_dynamic
    assert NoteTool.name in plan.thread_dynamic
    assert plan.thread_dynamic == sorted(plan.thread_dynamic)
    assert sorted(s["name"] for s in plan.dynamic_schemas) == plan.thread_dynamic
    relay = next(s for s in schemas if s["name"] == RelayTool.name)
    assert plan.native_groups == {
        "git": [
            {
                "name": "status",
                "description": relay["description"],
                "inputSchema": relay["inputSchema"],
                "annotations": {"readOnlyHint": True},
            }
        ]
    }
    assert plan.native_names == {"git": {"status": RelayTool.name}}
    assert plan.native_managed_tools == {"mcp__git__status"}
    assert plan.allowed == set(plan.thread_dynamic) | {RelayTool.name}


def test_a_resumed_thread_keeps_the_tool_set_it_started_with() -> None:
    fresh, _ = _plan()
    state = {"codex_tools": "old-fingerprint", "codex_dynamic_tools": ["question"]}
    resumed, _ = _plan(engine_state=state, resumed=True)
    assert resumed.thread_dynamic == ["question"]
    assert resumed.fingerprint == "old-fingerprint"
    # Tools added since are not callable; relay tools follow the registry.
    assert resumed.allowed == {"question", RelayTool.name}
    started = {
        "codex_tools": fresh.fingerprint,
        "codex_dynamic_tools": fresh.thread_dynamic,
    }
    unchanged, _ = _plan(engine_state=started, resumed=True)
    assert unchanged.fingerprint == fresh.fingerprint
    assert unchanged.thread_dynamic == fresh.thread_dynamic
    ignored, _ = _plan(engine_state=state)
    assert ignored.fingerprint == fresh.fingerprint


@pytest.mark.parametrize(
    ("engine_state", "resumed", "native_plan"),
    [
        ({}, False, True),
        ({"codex_dynamic_tools": ["question", "todowrite"]}, False, True),
        ({"codex_dynamic_tools": ["question"]}, True, True),
        ({"codex_dynamic_tools": ["question", "todowrite"]}, True, False),
        # Threads from before the tool set was recorded had the todo tool.
        ({"codex_tools": "old-fingerprint"}, True, False),
    ],
    ids=["new", "forked", "resumed", "resumed-todowrite", "resumed-unrecorded"],
)
def test_a_thread_has_one_todo_tool(engine_state, resumed, native_plan) -> None:
    plan, _ = _plan(engine_state=engine_state, resumed=resumed)
    assert plan.native_plan is native_plan
    offered = [
        "todowrite" in plan.thread_dynamic,
        "todowrite" in plan.allowed,
        "todowrite" in {schema["name"] for schema in plan.dynamic_schemas},
    ]
    assert offered == [not native_plan] * 3


def test_the_fingerprint_covers_relay_routing(monkeypatch) -> None:
    routed, _ = _plan()
    monkeypatch.setattr(RelayTool, "omit_tools_from", ("code_mode", "other"))
    assert _plan()[0].fingerprint != routed.fingerprint
    monkeypatch.setattr(RelayTool, "omit_tools_from", ())
    direct, _ = _plan()
    assert routed.fingerprint != direct.fingerprint
    assert RelayTool.name in direct.thread_dynamic
    assert direct.native_groups == {}

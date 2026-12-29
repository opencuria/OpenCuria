"""Tests for the OpenCuria tools Claude reaches through in-process MCP servers."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from claude_agent_sdk import (
    ClaudeSDKClient,
    PermissionResultDeny,
    ToolPermissionContext,
)
from pydantic import BaseModel

from apps.harness.agents.definitions import get_agent
from apps.harness.engines.claude import tool_surface
from apps.harness.engines.claude.deferred_calls import DeferredCall
from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.engines.claude.sdk_server import DynamicSdkServer
from apps.harness.engines.claude.servers import SERVER_NAME
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import (
    Tool,
    ToolContext,
    ToolError,
    ToolRegistry,
    ToolResult,
)
from tests.apps.harness.engines.claude.bridge_fixtures import bridge_case, continued
from tests.apps.harness.support.fakes import FakeAccessor
from tests.support.rendered_logs import SECRET as LOGGED_SECRET
from tests.support.rendered_logs import rendered_logs

SECRET = "fixture-secret-token"


class NoteArgs(BaseModel):
    text: str = ""


class NoteTool(Tool[NoteArgs]):
    """A plugin MCP tool proxied under a registry alias."""

    name = "mcp_notes_add"
    permission_key = "mcp_notes_add"
    original_name = "add"
    description = "Add a note."
    args_schema = NoteArgs

    def __init__(self, answer: ToolResult | Exception | None = None) -> None:
        self.answer = answer or ToolResult(output="noted")
        self.contexts: list[ToolContext] = []

    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        self.contexts.append(ctx)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _engine(tool: NoteTool | None = None) -> tuple[ClaudeEngine, list[dict[str, Any]]]:
    registry = default_tool_registry()
    registry.register(tool or NoteTool())
    engine, _, _, events = bridge_case(FakeAccessor(), registry=registry)
    return engine, events


def _names(schemas: list[dict[str, Any]]) -> set[str]:
    return {str(schema["name"]) for schema in schemas}


def test_only_registry_executed_tools_are_offered() -> None:
    engine, _ = _engine()
    names = _names(engine._schemas(get_agent("build"), "build", 0, 2))
    assert {"question", NoteTool.name} <= names
    assert not {"task", "read", "bash", "edit", "todowrite"} & names
    assert any(name.startswith("process_") for name in names)
    explore = _names(engine._schemas(get_agent("explore"), "build", 1, 2))
    assert NoteTool.name not in explore


def test_proxied_tools_keep_their_source_name_when_unambiguous() -> None:
    engine, _ = _engine()
    schemas = engine._schemas(get_agent("build"), "build", 0, 2)
    wire = _names(engine._bridge_schemas_for_sdk(schemas))
    assert "add" in wire
    assert NoteTool.name not in wire


def test_colliding_source_names_keep_the_registry_alias(monkeypatch) -> None:
    engine, _ = _engine()
    twin = NoteTool()
    monkeypatch.setattr(twin, "name", "mcp_notes_two")
    engine.tools.register(twin)
    schemas = engine._schemas(get_agent("build"), "build", 0, 2)
    wire = _names(engine._bridge_schemas_for_sdk(schemas))
    assert {NoteTool.name, "mcp_notes_two"} <= wire
    assert "add" not in wire


def test_source_names_never_shadow_registry_tools(monkeypatch) -> None:
    monkeypatch.setattr(NoteTool, "original_name", "question")
    engine, _ = _engine()
    schemas = engine._schemas(get_agent("build"), "build", 0, 2)
    wire = [str(s["name"]) for s in engine._bridge_schemas_for_sdk(schemas)]
    assert wire.count("question") == 1
    assert NoteTool.name in wire


def test_sdk_tools_map_wire_names_to_the_registry() -> None:
    engine, _ = _engine()
    schemas = engine._schemas(get_agent("build"), "build", 0, 2)
    definitions = engine._sdk_tools(schemas)
    assert "add" in {definition.name for definition in definitions}
    assert engine.wire_to_registry["add"] == NoteTool.name
    duplicated = [*schemas, schemas[0]]
    with pytest.raises(ValueError, match="not unique MCP identifiers"):
        engine._sdk_tools(duplicated)
    with pytest.raises(ValueError, match="not unique MCP identifiers"):
        engine._sdk_tools([{"name": "bad name", "description": ""}])


def test_prompt_tools_and_claude_names() -> None:
    engine, _ = _engine()
    (prompt,) = engine._prompt_tools(
        [{"name": "add", "input_schema": {"type": "object"}}]
    )
    assert (prompt.name, prompt.description) == ("mcp__opencuria__add", "add")
    engine._sdk_server_tools = {"opencuria-plugins": {NoteTool.name: "add"}}
    assert engine._claude_tool_name(NoteTool.name) == "mcp__opencuria-plugins__add"
    assert engine._claude_tool_name("question") == "question"


async def test_plugin_changes_need_an_active_client(monkeypatch) -> None:
    engine, _ = _engine()
    assert await engine._apply_plugin_changes("opencuria") == ""
    assert engine._options is not None

    async def refresh() -> object:
        return SimpleNamespace(
            tools_changed=False, message=lambda name: f"Plugins changed: {name('x')}"
        )

    engine._options = replace(engine._options, refresh_plugins=refresh)
    assert await engine._apply_plugin_changes("opencuria") == ""
    engine._client = ClaudeSDKClient()
    assert await engine._apply_plugin_changes("opencuria") == "Plugins changed: x"

    async def broken() -> object:
        raise RuntimeError(f"plugin service down: {LOGGED_SECRET}")

    engine._options = replace(engine._options, refresh_plugins=broken)
    with rendered_logs() as logs:
        assert await engine._apply_plugin_changes("opencuria") == ""
    logs.assert_secret_safe("claude_plugin_refresh_failed")


async def test_a_failed_plugin_publish_keeps_the_run_and_logs_no_text(
    monkeypatch,
) -> None:
    engine, _ = _engine()
    engine._client = ClaudeSDKClient()
    engine._sdk_server = DynamicSdkServer(SERVER_NAME)

    async def refuse(client: ClaudeSDKClient, servers: object) -> None:
        raise RuntimeError(f"CLI control request quoted {LOGGED_SECRET}")

    monkeypatch.setattr(tool_surface, "add_sdk_server", lambda *args: None)
    monkeypatch.setattr(tool_surface, "set_mcp_servers", refuse)
    with rendered_logs() as logs:
        await engine._publish_plugin_tools("opencuria")
    logs.assert_secret_safe("claude_plugin_tools_publish_failed")


async def test_counted_handlers_track_calls_and_append_notes(monkeypatch) -> None:
    engine, _ = _engine()
    seen: list[int] = []

    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        seen.append(engine._sdk_calls_in_flight["opencuria"])
        return {"content": [{"type": "text", "text": "ok"}]}

    async def note(server: str) -> str:
        return "New tools are available."

    monkeypatch.setattr(engine, "_apply_plugin_changes", note)
    result = await engine._counted(handler, "opencuria")({})
    assert seen == [1]
    assert engine._sdk_calls_in_flight["opencuria"] == 0
    assert result["content"][-1] == {"type": "text", "text": "New tools are available."}


async def test_attachment_directories_stay_below_the_run_root(monkeypatch) -> None:
    engine, _ = _engine()
    made: list[str] = []

    async def mkdir(path: str) -> None:
        made.append(path)

    monkeypatch.setattr(engine._runtime_state, "ensure_managed_dir", mkdir)
    engine._managed_root = "/workspace/.run"
    await engine._ensure_attachment_dir("/workspace/.run/config/attachments")
    for escaped in ("/workspace/.run", "/workspace/.runner/x", "/etc/x"):
        with pytest.raises(ValueError, match="escaped its run root"):
            await engine._ensure_attachment_dir(escaped)
    engine._managed_root = ""
    with pytest.raises(ValueError, match="escaped its run root"):
        await engine._ensure_attachment_dir("/workspace/.run/x")
    assert made == ["/workspace/.run/config/attachments"]


def _approve(
    engine: ClaudeEngine, call_id: str, parent: str | None = "parent-call"
) -> None:
    assert engine._bridge is not None
    engine._bridge.queue_mcp_call(NoteTool.name, {"text": "hi"}, call_id)
    engine.tool_events[call_id] = {
        "permission_decision": "allow",
        "agent_name": "build",
        "depth": 0,
        "started": True,
        "tool": NoteTool.name,
        "step": 1,
        "parent_tool_use_id": parent,
    }


def _text(result: dict[str, Any]) -> str:
    return "".join(block.get("text", "") for block in result["content"])


async def test_approved_calls_run_through_the_registry() -> None:
    tool = NoteTool()
    engine, _ = _engine(tool)
    _approve(engine, "c1")
    result = await engine._run_mcp_tool(NoteTool.name, {"text": "hi"})
    assert result == {"content": [{"type": "text", "text": "noted"}], "is_error": False}
    (context,) = tool.contexts
    assert (context.call_id, context.agent_scope) == ("c1", "claude:parent-call")
    assert engine.tool_results["c1"].output == "noted"


async def test_unapproved_or_inactive_calls_are_refused() -> None:
    engine, _events = _engine()
    idle = ClaudeEngine(tools=default_tool_registry(), accessor=FakeAccessor())
    outside = await idle._run_mcp_tool(NoteTool.name, {})
    assert "outside an active run" in _text(outside)
    assert outside["is_error"] is True
    assert "not approved" in _text(await engine._run_mcp_tool(NoteTool.name, {}))
    _approve(engine, "gone")
    del engine.tool_events["gone"]
    result = await engine._run_mcp_tool(NoteTool.name, {"text": "hi"})
    assert "no longer active" in _text(result)


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        (RuntimeError(f"db {SECRET}"), "OpenCuria tool execution failed"),
        (
            ToolError("x", content=[{"type": "text", "text": "Tool said no"}]),
            "Tool said no",
        ),
        (ToolResult(output="e" * 5000, metadata={"is_error": True}), "e" * 4000),
    ],
    ids=["raised", "tool-error", "error-result"],
)
async def test_failures_become_error_results(answer, text) -> None:
    engine, _ = _engine(NoteTool(answer))
    _approve(engine, "c1")
    result = await engine._run_mcp_tool(NoteTool.name, {"text": "hi"})
    assert result["is_error"] is True
    assert _text(result) == text
    assert SECRET not in str(result)


async def test_only_unexpected_tool_failures_are_logged_without_text() -> None:
    engine, _ = _engine(NoteTool(RuntimeError(f"db {LOGGED_SECRET}")))
    _approve(engine, "c1")
    with rendered_logs() as logs:
        await engine._run_mcp_tool(NoteTool.name, {"text": "hi"})
    logs.assert_secret_safe("claude_tool_execution_failed")

    engine, _ = _engine(NoteTool(ToolError(f"exit 2: {LOGGED_SECRET}")))
    _approve(engine, "c2")
    with rendered_logs() as logs:
        result = await engine._run_mcp_tool(NoteTool.name, {"text": "hi"})
    assert result["is_error"] is True
    assert not logs.events("claude_tool_execution_failed")
    assert LOGGED_SECRET not in logs.text


async def test_results_without_content_say_completed() -> None:
    engine, _ = _engine(NoteTool(ToolResult(output="")))
    _approve(engine, "c1")
    result = await engine._run_mcp_tool(NoteTool.name, {"text": "hi"})
    assert result == {
        "content": [{"type": "text", "text": "Tool completed."}],
        "is_error": False,
    }


def test_error_text_is_redacted_bounded_and_never_empty() -> None:
    engine, _ = _engine()
    engine.auth_env = {"TOKEN": SECRET, "SHORT": "ab"}
    assert engine._safe_error_text(f"failed: {SECRET}") == "failed: [redacted]"
    assert len(engine._safe_error_text("x" * 5000)) <= 4000
    assert len(engine._safe_error_text("x" * 50, limit=10)) == 10
    assert engine._safe_error_text("") == "Claude run failed"
    assert engine._safe_error_text("ab") == "ab"


def test_native_file_arguments_use_a_path_field() -> None:
    event_arguments = ClaudeEngine.event_arguments
    assert event_arguments("Read", {"file_path": "/w/a", "limit": 3}) == {
        "limit": 3,
        "path": "/w/a",
    }
    assert event_arguments("NotebookEdit", {"notebook_path": "/w/n"}) == {
        "path": "/w/n"
    }
    assert event_arguments("Bash", {"file_path": "/w/a"}) == {"file_path": "/w/a"}


async def test_children_get_their_own_scoped_definitions() -> None:
    engine, _ = _engine()
    definitions = await engine._agent_definitions()
    assert "computeruse" not in definitions
    assert "general" in definitions
    general = definitions["general"]
    assert general.mcpServers == ["opencuria"]
    assert "mcp__opencuria__add" in (general.tools or [])
    explore = definitions["explore"]
    assert "mcp__opencuria__add" not in (explore.tools or [])
    bare = ClaudeEngine(tools=ToolRegistry(), accessor=FakeAccessor())
    assert all(d.mcpServers == [] for d in (await bare._agent_definitions()).values())


async def test_permission_requests_need_an_active_bridge() -> None:
    engine = ClaudeEngine(tools=default_tool_registry(), accessor=FakeAccessor())
    with pytest.raises(RuntimeError, match="not initialized"):
        engine._permission_hooks()
    context = ToolPermissionContext(signal=None, suggestions=[])
    result = await engine._can_use_tool("Read", {}, context)
    assert isinstance(result, PermissionResultDeny)


def _pending(wire: str) -> DeferredCall:
    return DeferredCall("a", "a", wire, "identity", "tool", 1, queued=True)


def _goes_on(wire: str) -> ClaudeEngine:
    """Return an engine that serves its tools and goes on with a call of *wire*."""
    engine, _ = _engine()
    continued(engine, pending=_pending(wire))
    engine._serve_tools([{"name": "add"}])
    return engine


def _served(engine: ClaudeEngine) -> list[str]:
    """Return the MCP tools the CLI is offered, by their full names."""
    return [
        f"mcp__{server.name}__{name}"
        for server in (engine._sdk_server, engine._plugin_server)
        if server is not None
        for name in server.tool_names
    ]


def test_a_turn_goes_on_with_a_tool_that_is_still_there() -> None:
    engine = _goes_on("mcp__opencuria__add")
    assert _served(engine) == ["mcp__opencuria__add"]
    assert engine._with_pending_tool(["Bash"]) == ["Bash"]


def test_a_tool_of_a_plugin_enabled_mid_run_stays_on_its_server() -> None:
    """The CLI knows the deferred call by the server's name."""
    engine = _goes_on("mcp__opencuria_plugins__add")
    assert _served(engine) == ["mcp__opencuria__add", "mcp__opencuria_plugins__add"]
    assert set(engine._sdk_server_tools) == {"opencuria", "opencuria_plugins"}


@pytest.mark.parametrize("server", ["opencuria", "opencuria_plugins"])
async def test_a_tool_that_is_gone_is_offered_to_be_refused(server) -> None:
    """The CLI gives the turn up when it does not know the tool of its call."""
    engine = _goes_on(f"mcp__{server}__removed")
    assert f"mcp__{server}__removed" in _served(engine)
    assert "mcp__opencuria__add" in _served(engine)
    result = await engine._gone({})
    assert (result["is_error"], _text(result)) == (
        True,
        "This tool is no longer available",
    )


def test_a_native_tool_the_agent_lost_is_offered_for_its_call_only() -> None:
    engine = _goes_on("WebFetch")
    assert _served(engine) == ["mcp__opencuria__add"]
    assert engine._with_pending_tool(["Bash"]) == ["Bash", "WebFetch"]
    assert engine._with_pending_tool(["WebFetch"]) == ["WebFetch"]
    fresh, _ = _engine()
    assert fresh._with_pending_tool(["Bash"]) == ["Bash"]


async def test_a_question_is_asked_in_its_hook_and_answered_once() -> None:
    """The MCP call that follows gets the answers; it does not ask again."""
    tool = NoteTool(ToolResult(output="yes"))
    engine, _ = _engine(tool)
    _approve(engine, "c1")
    engine.tool_events["c1"]["registry_tool"] = NoteTool.name
    engine.tool_arguments["c1"] = {"text": "really?"}
    engine._public_ids["c1"] = "c0"
    await engine.ask_in_hook("c1", repeated=True)
    (context,) = tool.contexts
    assert (context.call_id, context.repeated) == ("c0", True)
    result = await engine._run_mcp_tool(NoteTool.name, {"text": "hi"})
    assert _text(result) == "yes"
    assert len(tool.contexts) == 1
    assert engine._hook_answers == {}


async def test_a_question_needs_an_active_run() -> None:
    idle = ClaudeEngine(tools=default_tool_registry(), accessor=FakeAccessor())
    with pytest.raises(RuntimeError, match="outside an active run"):
        await idle.ask_in_hook("c1", repeated=False)

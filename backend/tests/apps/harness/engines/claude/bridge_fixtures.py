"""Permission bridge and SDK MCP handler fixtures for the Claude engine tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import anyio
from claude_agent_sdk.types import SyncHookJSONOutput
from mcp.server.lowlevel.server import request_ctx
from mcp.server.models import InitializationOptions
from mcp.server.session import ServerSession
from mcp.shared.context import RequestContext
from mcp.shared.message import SessionMessage
from mcp.types import (
    CallToolRequest,
    CallToolRequestParams,
    RequestParams,
    ServerCapabilities,
)
from pydantic import BaseModel

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import PermissionCallback, RunOptions
from apps.harness.engines.claude.carry import ClaudeState, pack_turn
from apps.harness.engines.claude.deferred_calls import DeferredCall
from apps.harness.engines.claude.engine import ClaudeEngine, ClaudeSession
from apps.harness.engines.claude.hooks import ClaudeToolHooks
from apps.harness.engines.claude.permissionbridge import PermissionBridge, ToolPolicy
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import Usage
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import Tool, ToolContext, ToolRegistry, ToolResult


class PersistNoteArgs(BaseModel):
    """Arguments accepted by the bridge test MCP tool."""

    text: str


class PersistNoteTool(Tool):
    """Record dispatched raw arguments and call IDs without side effects."""

    name = "mcp_fixture_persist"
    original_name = "persist_note"
    permission_key = "fixture.persist_note"
    description = "Persist one fixture note."
    args_schema = PersistNoteArgs

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def title(self, args: BaseModel) -> str:
        return "Persist fixture note"

    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        validated = self.coerce_args(args)
        assert isinstance(validated, PersistNoteArgs)
        self.calls.append((validated.text, ctx.call_id))
        await asyncio.sleep(0)
        return ToolResult(output=f"stored {validated.text}")


def bridge_case(
    accessor: WorkspaceAccessor,
    *,
    agent: str = "build",
    mode: str = "build",
    evaluator: PermissionEvaluator | None = None,
    on_permission: PermissionCallback | None = None,
    registry: ToolRegistry | None = None,
    auto_approve: bool = False,
) -> tuple[ClaudeEngine, PermissionBridge, RunOptions, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    tools = registry or default_tool_registry()
    engine = ClaudeEngine(
        tools=tools,
        accessor=accessor,
        observers=EngineObservers(emit=emit),
        session=ClaudeSession(auth_env={"ANTHROPIC_API_KEY": "fixture-secret-token"}),
        evaluator=evaluator,
    )
    options = RunOptions(
        session_id="permission-bridge-test",
        workspace_id=accessor.workspace_id,
        on_permission=on_permission,
        auto_approve=auto_approve,
        max_depth=2,
    )
    definition = get_agent(agent)
    bridge = PermissionBridge(
        ToolPolicy(
            tools=tools,
            evaluator=engine.evaluator,
            agent=definition,
            mode=mode,
            max_depth=options.max_depth,
        ),
        options=options,
        engine=engine,
    )
    # Set the exact per-run state normally installed by ClaudeEngine.run(); no
    # SDK process or run-loop is needed for direct hook/handler tests.
    engine._options = options
    engine._agent = definition
    engine._bridge = bridge
    engine._mode = mode
    engine.managed_skill_names = {"selected-skill"}
    engine._bound.set()
    return engine, bridge, options, events


def continued(engine: ClaudeEngine, **facts: Any) -> ClaudeState:
    """Let *engine* go on with a Bash call that another worker put off."""
    pending = DeferredCall("a", "a", "Bash", "identity", "bash", 2, queued=True)
    state = ClaudeState(
        transcript="",
        pending=facts.pop("pending", pending),
        step=2,
        message_id="m-1",
        message_usage=Usage(1, 2, 3),
        finished_usage=Usage(4, 5, 9),
        usage=facts.pop("usage", Usage(10, 20, 30, 0.5)),
        cli_cost=facts.pop("cli_cost", 0.75),
        **facts,
    )
    assert engine._options is not None
    engine._options = replace(engine._options, resume=pack_turn(state))
    engine._reset_run_state()
    engine._continue_turn()
    engine._bound.set()
    return state


def permission_decision(result: SyncHookJSONOutput) -> object:
    """Return the PreToolUse permission decision of a hook result."""
    specific = dict(result.get("hookSpecificOutput") or {})
    return specific.get("permissionDecision")


def pre_hook(bridge: PermissionBridge, engine: ClaudeEngine):
    return ClaudeToolHooks(bridge, engine).pre_tool_use


def post_hook(bridge: PermissionBridge, engine: ClaudeEngine):
    return ClaudeToolHooks(bridge, engine).post_tool_use


def request_meta(tool_use_id: str, *, nested: bool = False) -> RequestParams.Meta:
    if nested:
        return RequestParams.Meta.model_validate(
            {"claudecode": {"toolUseId": tool_use_id}}
        )
    return RequestParams.Meta.model_validate({"claudecode/toolUseId": tool_use_id})


async def call_sdk_handler(
    handler: Any,
    tool_name: str,
    arguments: dict[str, Any],
    tool_use_id: str,
    *,
    nested_meta: bool = False,
) -> dict[str, Any]:
    """Invoke the SDK-registered MCP handler with real MCP request metadata."""
    request = CallToolRequest(
        params=CallToolRequestParams(
            name=tool_name,
            arguments=arguments,
            _meta=request_meta(tool_use_id, nested=nested_meta),
        )
    )
    async with _idle_server_session() as session:
        context: RequestContext[ServerSession, Any, Any] = RequestContext(
            request_id=tool_use_id,
            meta=request.params.meta,
            session=session,
            lifespan_context=None,
            request=request,
        )
        token = request_ctx.set(context)
        try:
            return await handler(arguments)
        finally:
            request_ctx.reset(token)


@asynccontextmanager
async def _idle_server_session() -> AsyncGenerator[ServerSession]:
    """A real MCP server session that receives nothing (handlers read only metadata).

    The session runs for the call, so its exit closes the streams it owns.
    """
    send_in, receive_in = anyio.create_memory_object_stream[SessionMessage | Exception](
        0
    )
    send_out, receive_out = anyio.create_memory_object_stream[SessionMessage](0)
    try:
        async with ServerSession(
            receive_in,
            send_out,
            InitializationOptions(
                server_name="fixture",
                server_version="1",
                capabilities=ServerCapabilities(),
            ),
        ) as session:
            yield session
    finally:
        for stream in (send_in, receive_in, send_out, receive_out):
            stream.close()

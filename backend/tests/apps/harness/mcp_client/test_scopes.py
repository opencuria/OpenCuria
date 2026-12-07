"""Exercise desktop actor lifetimes through their injected resource boundary."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pydantic import BaseModel
from typing_extensions import override

from apps.harness.access.base import MissingAccessor
from apps.harness.mcp_client.scopes import (
    DesktopAgentScopes,
    DesktopScopeResources,
    ScopedDesktopTool,
    close_desktop_agent_scope,
)
from apps.harness.tools.base import (
    Tool,
    ToolContext,
    ToolError,
    ToolRegistry,
    ToolResult,
)


async def test_resource_factory_runs_once_and_tears_down_in_its_opening_task() -> None:
    opened = []
    closed = []

    @asynccontextmanager
    async def open_runtime() -> AsyncGenerator[DesktopScopeResources, None]:
        owner = asyncio.current_task()
        opened.append(owner)
        resources = DesktopScopeResources(ToolRegistry())
        try:
            yield resources
        finally:
            assert asyncio.current_task() is owner
            resources.recordings.append("/workspace/child.mp4")
            closed.append(owner)

    scopes = DesktopAgentScopes(open_runtime)
    try:
        first, second = await asyncio.gather(
            scopes.tools("child"), scopes.tools("child")
        )
        assert first is second
        assert len(opened) == 1
        assert not closed
        await scopes.close("child")
        assert closed == opened
        assert scopes.recordings == ["/workspace/child.mp4"]
        with pytest.raises(ToolError, match="ended"):
            await scopes.tools("child")
        await scopes.close("child")
        assert closed == opened
    finally:
        await scopes.aclose()


async def test_failed_startup_is_reported_without_ending_other_actors() -> None:
    attempts = 0
    closed = []

    @asynccontextmanager
    async def open_runtime() -> AsyncGenerator[DesktopScopeResources, None]:
        nonlocal attempts
        attempts += 1
        number = attempts
        owner = asyncio.current_task()
        try:
            if number == 1:
                raise RuntimeError("setup failed")
            yield DesktopScopeResources(ToolRegistry())
        finally:
            assert asyncio.current_task() is owner
            closed.append(number)

    scopes = DesktopAgentScopes(open_runtime)
    with pytest.raises(RuntimeError, match="setup failed"):
        await scopes.tools("failed")
    assert closed == [1]
    assert isinstance(await scopes.tools("healthy"), ToolRegistry)
    await scopes.close("healthy")
    assert closed == [1, 2]
    with pytest.raises(RuntimeError, match="setup failed"):
        await scopes.aclose()


async def test_close_during_startup_joins_the_factory_cleanup() -> None:
    started = asyncio.Event()
    closed = asyncio.Event()

    @asynccontextmanager
    async def open_runtime() -> AsyncGenerator[DesktopScopeResources, None]:
        owner = asyncio.current_task()
        try:
            started.set()
            await asyncio.Event().wait()
            yield DesktopScopeResources(ToolRegistry())
        finally:
            assert asyncio.current_task() is owner
            await asyncio.sleep(0)
            closed.set()

    scopes = DesktopAgentScopes(open_runtime)
    waiter = asyncio.create_task(scopes.tools("child"))
    try:
        await started.wait()
        with pytest.raises(asyncio.CancelledError):
            await scopes.close("child")
        assert closed.is_set()
        with pytest.raises(asyncio.CancelledError):
            await waiter
    finally:
        await scopes.aclose()


class _EchoArgs(BaseModel):
    text: str = ""


class _EchoTool(Tool[_EchoArgs]):
    """Answers with its label so a test sees which registry ran it."""

    name = "mcp_computer-use_cua_repl_js"
    description = "Echo"
    args_schema = _EchoArgs
    permission_key = "mcp_computer-use_cua_repl_js"
    original_name = "js"

    def __init__(self, label: str) -> None:
        self.label = label
        self.started = asyncio.Event()
        self.block = False

    @override
    def title(self, args: _EchoArgs, /) -> str:
        return f"Echo {args.text}"

    @override
    def parameters_schema(self) -> dict[str, Any]:
        return {"type": "object", "properties": {"text": {"type": "string"}}}

    @override
    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        self.started.set()
        if self.block:
            await asyncio.Event().wait()
        return ToolResult(output=f"{self.label}:{self.coerce_args(args).text}")


def _scoped_world() -> tuple[DesktopAgentScopes, list[_EchoTool]]:
    children: list[_EchoTool] = []

    @asynccontextmanager
    async def open_runtime() -> AsyncGenerator[DesktopScopeResources, None]:
        registry = ToolRegistry()
        child = _EchoTool(f"child{len(children)}")
        children.append(child)
        registry.register(child)
        yield DesktopScopeResources(registry, recordings=[f"/r/{child.label}.mp4"])

    return DesktopAgentScopes(open_runtime), children


def _ctx(agent_scope: str = "") -> ToolContext:
    return ToolContext(
        session_id="s",
        workspace_id="w",
        accessor=MissingAccessor("w"),
        agent_scope=agent_scope,
    )


async def test_scoped_tool_keeps_the_source_surface_and_routes_by_agent_scope() -> None:
    scopes, _children = _scoped_world()
    parent = _EchoTool("parent")
    tool = ScopedDesktopTool(parent, scopes)
    try:
        assert (tool.name, tool.permission_key, vars(tool)["original_name"]) == (
            parent.name,
            parent.permission_key,
            "js",
        )
        assert tool.title(_EchoArgs(text="x")) == "Echo x"
        assert tool.parameters_schema() == parent.parameters_schema()
        assert (await tool.execute({"text": "a"}, _ctx())).output == "parent:a"
        assert (await tool.execute({"text": "b"}, _ctx("one"))).output == "child0:b"
        assert (await tool.execute({"text": "c"}, _ctx("one"))).output == "child0:c"
        assert (await tool.execute({"text": "d"}, _ctx("two"))).output == "child1:d"
    finally:
        await scopes.aclose()
    assert sorted(scopes.recordings) == ["/r/child0.mp4", "/r/child1.mp4"]


async def test_scope_without_the_tool_refuses_the_call() -> None:
    scopes, _children = _scoped_world()
    try:
        with pytest.raises(ToolError, match="unavailable for this agent"):
            await scopes.execute("one", "other_tool", {}, _ctx("one"))
    finally:
        await scopes.aclose()


async def test_closing_a_child_cancels_its_pending_calls_only() -> None:
    scopes, children = _scoped_world()
    tool = ScopedDesktopTool(_EchoTool("parent"), scopes)
    await scopes.tools("one")
    await scopes.tools("two")
    children[0].block = True
    pending = asyncio.create_task(tool.execute({"text": "x"}, _ctx("one")))
    await children[0].started.wait()
    try:
        await scopes.close("one")
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert (await tool.execute({"text": "y"}, _ctx("two"))).output == "child1:y"
        with pytest.raises(ToolError, match="ended"):
            await tool.execute({"text": "z"}, _ctx("one"))
    finally:
        await scopes.aclose()


async def test_closed_manager_refuses_new_scopes() -> None:
    scopes, children = _scoped_world()
    await scopes.aclose()
    with pytest.raises(ToolError, match="scope has ended"):
        await scopes.tools("late")
    assert children == []


async def test_child_scopes_are_bounded() -> None:
    scopes, children = _scoped_world()
    try:
        for index in range(128):
            await scopes.tools(f"child-{index}")
        with pytest.raises(ToolError, match="agent limit reached"):
            await scopes.tools("one-too-many")
        assert len(children) == 128
        assert isinstance(await scopes.tools("child-0"), ToolRegistry)
    finally:
        await scopes.aclose()


async def test_close_desktop_agent_scope_notifies_each_manager_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, _ = _scoped_world()
    second, _ = _scoped_world()
    closed: list[tuple[int, str]] = []
    for number, manager in enumerate((first, second)):

        async def record(identity: str, number: int = number) -> None:
            closed.append((number, identity))

        monkeypatch.setattr(manager, "close", record)
    registry = ToolRegistry()
    registry.register(ScopedDesktopTool(_EchoTool("a"), first))
    other = _EchoTool("b")
    other.name = "mcp_computer-use_cua_repl_other"
    registry.register(ScopedDesktopTool(other, first))
    third = _EchoTool("c")
    third.name = "mcp_computer-use_cua_repl_third"
    registry.register(ScopedDesktopTool(third, second))
    plain = _EchoTool("plain")
    plain.name = "plain"
    registry.register(plain)
    await close_desktop_agent_scope(registry, "child")
    assert sorted(closed) == [(0, "child"), (1, "child")]

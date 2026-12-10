"""Agentic loop tool calls that run in parallel or contend for a path."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel, Field

from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import Tool, ToolContext, ToolError, ToolResult
from apps.harness.tools.file_locks import get_lock
from tests.apps.harness.support.fakes import (
    FakeAccessor,
    FakeProvider,
    parallel_tool_step,
    text_step,
)
from tests.support.rendered_logs import SECRET, rendered_logs


class ProbeArgs(BaseModel):
    """Arguments for the parallel probe tool."""

    key: str = Field(default="")


class ProbeTool(Tool):
    """Test tool that can overlap concurrent executions."""

    name = "probe"
    description = "Parallel probe"
    args_schema = ProbeArgs

    def __init__(self) -> None:
        self.started: dict[str, asyncio.Event] = {}
        self.release: dict[str, asyncio.Event] = {}
        self.running = 0
        self.max_running = 0
        self.finish_order: list[str] = []

    def events_for(self, key: str) -> tuple[asyncio.Event, asyncio.Event]:
        """Return started/release events for *key*."""
        started = self.started.setdefault(key, asyncio.Event())
        release = self.release.setdefault(key, asyncio.Event())
        return started, release

    async def execute(self, args: BaseModel | dict[str, object], ctx) -> ToolResult:
        """Wait until released; track overlap."""
        validated = self.coerce_args(args)
        assert isinstance(validated, ProbeArgs)
        key = validated.key or ctx.call_id
        started, release = self.events_for(key)
        self.running += 1
        self.max_running = max(self.max_running, self.running)
        started.set()
        try:
            await release.wait()
        finally:
            self.running -= 1
        self.finish_order.append(key)
        return ToolResult(output=f"done-{key}")


class BoomTool(Tool):
    """Test tool that always fails."""

    name = "boom"
    description = "Always fails"
    args_schema = ProbeArgs

    async def execute(self, args: BaseModel | dict[str, object], ctx) -> ToolResult:
        """Raise immediately."""
        raise RuntimeError("boom")


async def test_parallel_tools_overlap_and_preserve_call_order() -> None:
    """Independent calls in one step overlap; history stays in call order."""
    probe = ProbeTool()
    registry = default_tool_registry()
    registry.register(probe)
    provider = FakeProvider(
        [
            parallel_tool_step(
                [
                    ("probe", {"key": "a"}, "c1"),
                    ("probe", {"key": "b"}, "c2"),
                ]
            ),
            text_step("both done"),
        ]
    )
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=registry,
        accessor=FakeAccessor(files={}),
        emit=emit,
    )
    started_a, release_a = probe.events_for("a")
    started_b, release_b = probe.events_for("b")
    run_task = asyncio.create_task(runner.run("go", "build", "m", "build"))
    await asyncio.wait_for(started_a.wait(), timeout=2)
    await asyncio.wait_for(started_b.wait(), timeout=2)
    assert probe.max_running == 2
    release_b.set()
    release_a.set()
    result = await run_task
    assert result.output == "both done"
    assert probe.finish_order == ["b", "a"]
    history = provider.messages[1]
    tool_ids = [message.tool_call_id for message in history if message.role == "tool"]
    assert tool_ids == ["c1", "c2"]


@pytest.mark.parametrize("cancelled", [False, True])
async def test_parallel_tool_failure_does_not_cancel_sibling(cancelled: bool) -> None:
    """One failing/interrupted call still lets the sibling and run complete."""
    probe = ProbeTool()
    registry = default_tool_registry()
    registry.register(probe)

    class InterruptedTool(BoomTool):
        async def execute(self, args, ctx):
            raise asyncio.CancelledError()

    registry.register(InterruptedTool() if cancelled else BoomTool())
    provider = FakeProvider(
        [
            parallel_tool_step(
                [
                    ("boom", {"key": "x"}, "c1"),
                    ("probe", {"key": "ok"}, "c2"),
                ]
            ),
            text_step("recovered"),
        ]
    )
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=registry,
        accessor=FakeAccessor(files={}),
        emit=emit,
    )
    started_ok, release_ok = probe.events_for("ok")
    run_task = asyncio.create_task(runner.run("go", "build", "m", "build"))
    await asyncio.wait_for(started_ok.wait(), timeout=2)
    release_ok.set()
    result = await run_task
    assert result.output == "recovered"
    assert not any(event["type"] == "aborted" for event in events)
    outputs = [message for message in provider.messages[-1] if message.role == "tool"]
    assert [message.tool_call_id for message in outputs] == ["c1", "c2"]
    if cancelled:
        assert isinstance(outputs[0].content, str)
        assert "interrupted unexpectedly" in outputs[0].content
    assert any(
        event["type"] == "tool_error" and event.get("call_id") == "c1"
        for event in events
    )
    assert any(
        event["type"] == "tool_completed" and event.get("call_id") == "c2"
        for event in events
    )


async def test_abort_cancels_in_flight_parallel_tools() -> None:
    """Cancelling the run cancels every in-flight tool task."""
    probe = ProbeTool()
    registry = default_tool_registry()
    registry.register(probe)
    provider = FakeProvider(
        [
            parallel_tool_step(
                [
                    ("probe", {"key": "a"}, "c1"),
                    ("probe", {"key": "b"}, "c2"),
                ]
            ),
            text_step("never"),
        ]
    )
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=registry,
        accessor=FakeAccessor(files={}),
        emit=emit,
    )
    started_a, _release_a = probe.events_for("a")
    started_b, _release_b = probe.events_for("b")
    run_task = asyncio.create_task(runner.run("go", "build", "m", "build"))
    await asyncio.wait_for(started_a.wait(), timeout=2)
    await asyncio.wait_for(started_b.wait(), timeout=2)
    run_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run_task
    assert any(event["type"] == "aborted" for event in events)


def _ctx(accessor: FakeAccessor) -> ToolContext:
    return ToolContext(session_id="s", workspace_id="w", accessor=accessor)


async def test_concurrent_edits_serialize_on_path_lock() -> None:
    """Concurrent edits on one path serialize (no lost update)."""
    from apps.harness.access.file_types import FileContent
    from apps.harness.tools.files import EditTool

    class RmwAccessor(FakeAccessor):
        def __init__(self) -> None:
            super().__init__(files={"/workspace/n.txt": b"0"})
            self.reads = 0

        async def read_file(self, path: str, max_size=None) -> FileContent:
            self.reads += 1
            content = self.files[path]
            await asyncio.sleep(0.02)  # widen the lost-update race
            return FileContent(content=content, size=len(content))

    accessor = RmwAccessor()
    ctx = _ctx(accessor)

    async def bump(token: str) -> None:
        for _ in range(5):
            for _attempt in range(20):
                try:
                    stored = await accessor.read_file("/workspace/n.txt")
                    await EditTool().execute(
                        {
                            "path": "n.txt",
                            "old_string": stored.content.decode(),
                            "new_string": stored.content.decode() + token,
                        },
                        ctx,
                    )
                    break
                except ToolError:
                    await asyncio.sleep(0.005)

    await asyncio.gather(bump("a"), bump("b"))
    final = accessor.files["/workspace/n.txt"].decode()
    assert final.startswith("0")
    assert sorted(final[1:]) == sorted("aaaaabbbbb")
    assert get_lock("/workspace/n.txt") is get_lock("/workspace/n.txt")


async def test_an_unexpected_dispatch_failure_is_logged_without_its_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = FakeProvider(
        [parallel_tool_step([("probe", {"key": "x"}, "c1")]), text_step("recovered")]
    )

    async def emit(event: dict[str, Any]) -> None:
        del event

    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=emit,
    )

    async def failing(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"dispatch said {SECRET}")

    monkeypatch.setattr(runner, "_dispatch_tool_call", failing)
    with rendered_logs() as logs:
        result = await runner.run("go", "build", "m", "build")

    assert result.output == "recovered"
    logs.assert_secret_safe("tool_dispatch_failed")
    assert logs.event("tool_dispatch_failed")["error_type"] == "RuntimeError"

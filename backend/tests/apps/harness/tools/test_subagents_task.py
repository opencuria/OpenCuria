"""Tests for the M5 task (subagent) tool and todo events."""

from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock

import pytest

from apps.harness.contracts.engine import RunOptions
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolContext, ToolError, ToolResult
from apps.harness.tools.subagents import (
    TASK_OUTPUT_MAX_CHARS,
    TaskArgs,
    TaskTool,
    build_task_result,
)
from tests.apps.harness.support.fakes import (
    FakeAccessor,
    FakeProvider,
    text_step,
    tool_step,
)


def _ctx(accessor: FakeAccessor, **kwargs: Any) -> ToolContext:
    return ToolContext(
        session_id="sess-parent",
        workspace_id="ws-1",
        accessor=accessor,
        **kwargs,
    )


async def test_task_dispatches_callback(fake_accessor: FakeAccessor) -> None:
    """Validated arguments and the service result pass through unchanged."""
    expected = ToolResult(output="child says hi", metadata={"task_id": "child"})
    callback = AsyncMock(return_value=expected)
    ctx = _ctx(fake_accessor, run_subagent=callback)
    args = TaskArgs(
        description="research",
        prompt="look around",
        agent="explore",
        task_id="existing-child",
        model_override="child-model",
    )

    result = await TaskTool().execute(args.model_dump(), ctx)

    assert result is expected
    callback.assert_awaited_once()
    assert callback.await_args is not None
    dispatched_args, dispatched_ctx, subtask_id = callback.await_args.args
    assert dispatched_args == args
    assert dispatched_ctx is ctx
    assert re.fullmatch(r"[0-9a-f]+", subtask_id)


async def test_task_rejects_unknown_and_primary_agents(fake_accessor) -> None:
    """Unknown, primary, and hidden agent names are rejected."""
    callback = AsyncMock()
    ctx = _ctx(fake_accessor, run_subagent=callback)
    tool = TaskTool()
    for bad in ("build", "plan", "title", "compaction", "nope"):
        with pytest.raises(ToolError, match="Unknown subagent"):
            await tool.execute(
                {"description": "d", "prompt": "p", "subagent_type": bad}, ctx
            )
    with pytest.raises(ToolError, match="Unknown subagent"):
        await tool.execute({"description": "d", "prompt": "p", "agent": "build"}, ctx)
    callback.assert_not_awaited()


async def test_explore_child_is_read_only(fake_accessor) -> None:
    """Explore child denies edit via permissions (deny path, no ask)."""
    events: list[dict[str, Any]] = []

    async def _emit(event: dict[str, Any]) -> None:
        events.append(event)

    provider = FakeProvider(
        [
            tool_step("edit", {"path": "a.txt", "a": "b"}),
            text_step("refused, done"),
        ]
    )
    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(),
        accessor=fake_accessor,
        emit=_emit,
    )
    result = await runner.run(
        "research", "explore", "m", "build", RunOptions(depth=1, max_depth=1)
    )
    assert result.output == "refused, done"
    assert "edit" not in provider.calls[0]["tools"]
    assert "read" in provider.calls[0]["tools"]


@pytest.mark.parametrize("many_lines", [False, True])
async def test_task_long_output_spills_full_answer(
    fake_accessor: FakeAccessor, many_lines: bool
) -> None:
    """Long answers retain one complete, readable UTF-8 copy on disk."""
    output = ("ä\n" * 6000 if many_lines else "ä" * 9000) + "\nmissing conclusion"
    result = await build_task_result(
        "child", output, _ctx(fake_accessor), agent="general", metadata={}
    )
    assert result.truncated is True
    assert result.metadata["truncated"] is True
    assert "truncated" in result.output
    assert '<task id="' in result.output
    path = result.metadata["output_path"]
    assert result.output.count(f"Full output: {path}.") == 1
    assert "Use read with offset/limit or grep" in result.output
    assert "missing conclusion" not in result.output
    assert fake_accessor.written == {path: output.encode("utf-8")}
    assert len(result.output) < TASK_OUTPUT_MAX_CHARS + 1000


@pytest.mark.parametrize("many_lines", [False, True])
async def test_task_spill_failure_keeps_preview(
    fake_accessor: FakeAccessor, monkeypatch: pytest.MonkeyPatch, many_lines: bool
) -> None:
    """A failed spill never fails the task or points at an incomplete answer."""
    attempts: list[bytes] = []

    async def fail_write(path: str, content: bytes, mode: int = 0o644) -> None:
        attempts.append(content)
        raise PermissionError("write denied")

    monkeypatch.setattr(fake_accessor, "write_file", fail_write)
    output = ("x\n" * 6000 if many_lines else "x" * 9000) + "\nconclusion"
    result = await build_task_result(
        "child", output, _ctx(fake_accessor), agent="general", metadata={}
    )
    assert result.truncated is True
    assert '<task id="' in result.output
    assert "truncated" in result.output
    assert "Full output:" not in result.output
    assert "output_path" not in result.metadata
    assert attempts == [output.encode("utf-8")]
    assert not fake_accessor.written


async def test_task_envelope_carries_resumable_task_id(fake_accessor) -> None:
    """Bounded task output embeds the persistent task_id for resume."""
    task_id = "persisted-child"
    result = await build_task_result(
        task_id,
        "hello",
        _ctx(fake_accessor),
        agent="general",
        metadata={"task_id": task_id},
    )
    assert result.metadata["task_id"] == task_id
    assert result.truncated is False
    assert not fake_accessor.written
    assert f'<task id="{task_id}" state="completed">' in result.output
    assert "<task_result>" in result.output
    assert "hello" in result.output


@pytest.mark.django_db(transaction=True)
async def test_todo_updated_event_after_todowrite(
    fake_accessor, harness_session
) -> None:
    """todowrite completion emits todo_updated with the stored list."""
    registry = default_tool_registry()
    provider = FakeProvider(
        [
            tool_step(
                "todowrite",
                {"todos": [{"content": "do it", "status": "in_progress"}]},
            ),
            text_step("noted"),
        ]
    )
    events: list[dict[str, Any]] = []

    async def _emit(event):
        events.append(event)

    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=registry,
        evaluator=PermissionEvaluator(),
        accessor=fake_accessor,
        emit=_emit,
    )
    result = await runner.run(
        "track", "build", "m", "build", RunOptions(session_id=str(harness_session.id))
    )
    assert result.output == "noted"
    updated = [e for e in events if e["type"] == "todo_updated"]
    assert updated
    assert updated[0]["todos"][0]["id"]
    assert updated[0]["todos"][0]["content"] == "do it"
    assert updated[0]["todos"][0]["status"] == "in_progress"


async def test_runner_withholds_task_at_max_depth(fake_accessor) -> None:
    """At depth >= max_depth the loop withholds task from the provider."""
    provider = FakeProvider([text_step("done")])
    events: list[dict[str, Any]] = []

    async def _emit(event):
        events.append(event)

    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(),
        accessor=fake_accessor,
        emit=_emit,
    )
    await runner.run("p", "build", "m", "build", RunOptions(depth=1, max_depth=1))
    assert "task" not in provider.calls[0]["tools"]
    assert "read" in provider.calls[0]["tools"]


async def test_runner_denies_direct_nested_task_call(fake_accessor) -> None:
    """A task tool call smuggled to depth 1 errors without executing."""
    provider = FakeProvider(
        [
            tool_step("task", {"description": "nested", "prompt": "deep"}),
            text_step("stopped"),
        ]
    )
    events: list[dict[str, Any]] = []

    async def _emit(event):
        events.append(event)

    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(),
        accessor=fake_accessor,
        emit=_emit,
    )
    result = await runner.run(
        "p", "build", "m", "build", RunOptions(depth=1, max_depth=1)
    )
    assert result.output == "stopped"
    errors = [e for e in events if e["type"] == "tool_error"]
    assert errors
    assert "depth limit" in errors[0]["error"]

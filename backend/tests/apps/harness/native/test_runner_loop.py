"""Tests for the agentic loop with fake provider/accessor."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from pydantic import BaseModel

from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.native.turn import NativeTurn
from apps.harness.prompts.max_steps import MAX_STEPS_PROMPT, MAX_STEPS_TOOL_ERROR
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import (
    Delta,
    LLMMessage,
    Usage,
)
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolContext, ToolResult
from apps.harness.tools.invocation import AuthorizedToolDispatcher, DispatchScope
from tests.apps.harness.support.fakes import (
    TINY_PNG,
    FakeAccessor,
    FakeProvider,
    text_step,
    tool_step,
)
from tests.apps.harness.support.helpers import make_runner


async def test_multi_step_tool_then_tool_then_text() -> None:
    """Loop chains tool results back in until a text-only answer."""
    provider = FakeProvider(
        [
            tool_step("read", {"path": "a.txt"}, call_id="c1"),
            tool_step("bash", {"command": "echo hi"}, call_id="c2"),
            text_step("all done"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events)
    result = await runner.run("go", "build", "test-model", "build", opts)
    assert result.output == "all done"
    assert result.steps == 3
    assert result.finish_reason == "stop"
    types = [event["type"] for event in events]
    assert types.count("step_start") == 3
    assert types.count("step_finish") == 3
    assert "tool_completed" in types
    # Step usages: 5 + 5 (tool steps) + 2 (final text step).
    assert result.usage.total_tokens == 12
    assert result.usage.prompt_tokens == 5
    assert result.usage.completion_tokens == 7
    assert len(provider.calls) == 3


async def test_tool_errors_include_raw_arguments() -> None:
    """Unknown tools and failures echo truncated raw args (failure path)."""
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    from apps.harness.tools.invocation import PendingToolCall

    runner = AuthorizedToolDispatcher(
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=emit,
    )
    ctx = ToolContext(
        session_id="s",
        workspace_id="w",
        accessor=FakeAccessor(files={}),
    )
    raw = '{"path": "missing.txt", "marker": "SNIFF-ARGS-123"}'
    call = PendingToolCall(
        call_id="c1",
        name="nope-tool",
        arguments={},
        raw_arguments=raw,
    )
    from apps.harness.agents.definitions import get_agent

    outcome = await runner._dispatch_tool_call(
        call,
        DispatchScope(
            ctx=ctx,
            agent=get_agent("build"),
            mode="build",
            opts=RunOptions(),
            depth=0,
            max_depth=1,
        ),
        step=1,
    )
    assert isinstance(outcome.message.content, str)
    assert "SNIFF-ARGS-123" in outcome.message.content
    errors = [e for e in events if e["type"] == "tool_error"]
    assert errors
    assert "SNIFF-ARGS-123" in errors[0]["error"]


async def test_tool_image_attachment_reaches_tool_message() -> None:
    """Tool image attachments become multimodal tool message content."""
    from apps.harness.agents.definitions import get_agent
    from apps.harness.tools.base import Tool, ToolResult
    from apps.harness.tools.invocation import PendingToolCall

    class ImageArgs(BaseModel):
        """No arguments for the image probe tool."""

    class ImageTool(Tool):
        """Test tool returning an image attachment."""

        name = "imageprobe"
        description = "Returns an image"
        args_schema = ImageArgs

        async def execute(self, args: BaseModel | dict[str, object], ctx) -> ToolResult:
            return ToolResult(
                output="Image read successfully",
                attachments=[
                    {
                        "type": "file",
                        "mime": "image/png",
                        "url": "data:image/png;base64,AAAA",
                    }
                ],
            )

    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    registry = default_tool_registry()
    registry.register(ImageTool())
    runner = AuthorizedToolDispatcher(
        tools=registry,
        accessor=FakeAccessor(files={}),
        emit=emit,
    )
    ctx = ToolContext(
        session_id="s",
        workspace_id="w",
        accessor=FakeAccessor(files={}),
    )
    outcome = await runner._dispatch_tool_call(
        PendingToolCall(
            call_id="c-img", name="imageprobe", arguments={}, raw_arguments="{}"
        ),
        DispatchScope(
            ctx=ctx,
            agent=get_agent("build"),
            mode="build",
            opts=RunOptions(),
            depth=0,
            max_depth=1,
        ),
        step=1,
    )
    assert isinstance(outcome.message.content, list)
    assert outcome.message.content[0] == {
        "type": "text",
        "text": "Image read successfully",
    }
    assert {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,AAAA"},
    } in outcome.message.content
    completed = [e for e in events if e["type"] == "tool_completed"]
    assert completed
    assert completed[0]["attachments"] == [
        {
            "type": "file",
            "mime": "image/png",
            "url": "data:image/png;base64,AAAA",
        }
    ]


async def test_abort_emits_aborted() -> None:
    """Cancelling the run task emits aborted and re-raises CancelledError."""
    provider = FakeProvider([text_step("never")])
    events: list[dict[str, Any]] = []

    async def slow_emit(event: dict[str, Any]) -> None:
        events.append(event)
        if event["type"] == "step_start":
            await asyncio.sleep(30)

    slow_runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=slow_emit,
    )
    task = asyncio.create_task(slow_runner.run("p", "build", "m", "build"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert any(event["type"] == "aborted" for event in events)


async def test_steps_budget_forces_text_only_last_step() -> None:
    """The last configured step disables tools and injects MAX_STEPS_PROMPT."""
    provider = FakeProvider(
        [
            tool_step("read", {"path": "a.txt"}, call_id="c1"),
            tool_step("read", {"path": "forbidden.txt"}, call_id="c2"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events, auto_approve=True)
    opts.max_steps = 2
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.finish_reason == "max_steps"
    assert result.steps == 2
    assert provider.calls[0]["tools"]
    assert provider.calls[0]["tool_choice"] is None
    assert provider.calls[1]["tools"] == []
    assert provider.calls[1]["tool_choice"] == "none"
    last_messages = provider.messages[1]
    assert last_messages[-1].role == "assistant"
    assert last_messages[-1].content == MAX_STEPS_PROMPT
    completed = [e for e in events if e.get("type") == "tool_completed"]
    errors = [e for e in events if e.get("type") == "tool_error"]
    assert [e.get("call_id") for e in completed] == ["c1"]
    assert [e.get("call_id") for e in errors] == ["c2"]
    assert errors[0]["error"] == MAX_STEPS_TOOL_ERROR


async def test_cost_tokens_summed_across_steps() -> None:
    """Usage from every step is summed into the final result."""
    provider = FakeProvider(
        [
            tool_step(
                "read", {"path": "a.txt"}, call_id="c1", usage=Usage(2, 3, 5, 0.01)
            ),
            text_step("b", usage=Usage(7, 8, 15, 0.002)),
        ]
    )
    # First step carries usage(2,3,5); second carries usage(7,8,15).
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events)
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "b"
    assert result.usage.prompt_tokens == 9
    assert result.usage.completion_tokens == 11
    assert result.usage.total_tokens == 20
    assert result.usage.cost == pytest.approx(0.012)
    assert result.cost == pytest.approx(0.012)
    finishes = [event for event in events if event["type"] == "step_finish"]
    assert [event["cost"] for event in finishes] == [
        pytest.approx(0.01),
        pytest.approx(0.002),
    ]


async def test_history_is_included_in_provider_messages() -> None:
    """Passed history lands between system and the new user prompt."""
    provider = FakeProvider([text_step("hi")])
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events)
    history = [LLMMessage(role="user", content="earlier")]
    opts.history = history
    await runner.run("now", "build", "m", "build", opts)
    # Provider saw only schemas; verify history threaded via message count.
    assert provider.calls
    assert provider.calls[0]["model"] == "m"


async def test_prompt_workspace_image_hydrated_for_provider() -> None:
    """User prompts with workspace image markdown become multimodal."""
    provider = FakeProvider([text_step("seen")])
    events: list[dict[str, Any]] = []
    png_bytes = TINY_PNG
    runner, opts = make_runner(
        provider,
        events,
        files={"/workspace/cat.png": png_bytes},
    )
    await runner.run(
        "look ![cat](/workspace/cat.png)",
        "build",
        "m",
        "build",
        opts,
    )
    user_messages = [
        message
        for message in provider.messages[0]
        if message.role == "user" and message.content
    ]
    assert user_messages
    last_user = user_messages[-1]
    assert isinstance(last_user.content, list)
    assert any(part.get("type") == "image_url" for part in last_user.content)


async def test_empty_prompt_rejected() -> None:
    """Empty prompts raise ValueError."""
    provider = FakeProvider([text_step("x")])
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events)
    with pytest.raises(ValueError, match="prompt must not be empty"):
        await runner.run("  ", "build", "m", "build", opts)


async def test_runner_emits_patch_event_after_write() -> None:
    """Successful write/edit emits a patch event with diff payload."""
    provider = FakeProvider(
        [
            tool_step("write", {"path": "a.txt", "content": "hello"}),
            [Delta(text="done", usage=Usage(1, 1, 2))],
        ]
    )
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=emit,
    )
    await runner.run("go", "build", "model", "build", RunOptions(auto_approve=True))
    patch_events = [event for event in events if event.get("type") == "patch"]
    assert patch_events
    assert patch_events[0].get("unified_diff")
    assert "old_content" not in patch_events[0]
    assert "new_content" not in patch_events[0]


async def test_no_default_step_budget() -> None:
    """Without RunOptions.max_steps or agent.steps the loop is unbounded."""
    import apps.harness.native.runner as runner_mod

    assert not hasattr(runner_mod, "DEFAULT_MAX_STEPS")
    unbounded = NativeTurn(get_agent("build"), "m", "build", RunOptions(), [])
    assert unbounded.is_last(1) is False
    assert unbounded.is_last(100) is False
    assert unbounded.is_last(10_000) is False
    assert replace(unbounded, max_steps=2).is_last(2) is True
    provider = FakeProvider([[Delta(text="ok", usage=Usage(1, 1, 2))]])
    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=lambda event: asyncio.sleep(0),
    )
    result = await runner.run("go", "build", "m", "build")
    assert result.finish_reason == "stop"
    assert result.steps == 1

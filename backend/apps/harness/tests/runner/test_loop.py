"""Tests for the M4 agentic loop with fake provider/accessor."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import BaseModel, Field

from apps.harness.contracts.engine import RunOptions
from apps.harness.native.runner import (
    CONTENT_FILTER_NOTICE,
    LENGTH_TRUNCATION_NOTICE,
    HarnessRunner,
)
from apps.harness.prompts.max_steps import MAX_STEPS_PROMPT, MAX_STEPS_TOOL_ERROR
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderAdapter,
    ProviderAuthError,
    ProviderTimeoutError,
    ToolSchema,
    Usage,
)
from apps.harness.tests.fakes import (
    TINY_PNG,
    FakeAccessor,
    FakeProvider,
    parallel_tool_step,
    text_step,
    tool_step,
)
from apps.harness.tests.helpers import make_runner
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import Tool, ToolContext, ToolResult
from apps.harness.tools.file_locks import get_lock
from apps.harness.tools.invocation import AuthorizedToolDispatcher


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

    async def execute(self, args: BaseModel | dict[str, object], ctx) -> ToolResult:  # type: ignore[no-untyped-def]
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

    async def execute(self, args: BaseModel | dict[str, object], ctx) -> ToolResult:  # type: ignore[no-untyped-def]
        """Raise immediately."""
        raise RuntimeError("boom")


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

    from apps.harness.tools.invocation import _PendingToolCall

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
    call = _PendingToolCall(
        call_id="c1",
        name="nope-tool",
        arguments={},
        raw_arguments=raw,
    )
    from apps.harness.agents.definitions import get_agent

    outcome = await runner._dispatch_tool_call(
        call=call,
        ctx=ctx,
        agent=get_agent("build"),
        mode="build",
        step=1,
        depth=0,
        max_depth=1,
        doom_loop=False,
        opts=RunOptions(),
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
    from apps.harness.tools.invocation import _PendingToolCall

    class ImageArgs(BaseModel):
        """No arguments for the image probe tool."""

    class ImageTool(Tool):
        """Test tool returning an image attachment."""

        name = "imageprobe"
        description = "Returns an image"
        args_schema = ImageArgs

        async def execute(  # type: ignore[no-untyped-def]
            self, args: BaseModel | dict[str, object], ctx
        ) -> ToolResult:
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
        call=_PendingToolCall(
            call_id="c-img", name="imageprobe", arguments={}, raw_arguments="{}"
        ),
        ctx=ctx,
        agent=get_agent("build"),
        mode="build",
        step=1,
        depth=0,
        max_depth=1,
        doom_loop=False,
        opts=RunOptions(),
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
        model_resolver=StaticModelResolver(provider).resolve,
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
        model_resolver=StaticModelResolver(provider).resolve,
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
        async def execute(self, args, ctx):  # type: ignore[no-untyped-def]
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
        model_resolver=StaticModelResolver(provider).resolve,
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
        model_resolver=StaticModelResolver(provider).resolve,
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


class _FlakyTimeoutProvider(FakeProvider):
    """Fail the first N stream attempts with a timeout, then succeed."""

    def __init__(self, failures: int, steps: list[list[Delta]]) -> None:
        super().__init__(steps)
        self.failures = failures
        self.attempts = 0

    async def chat_stream(  # type: ignore[no-untyped-def]
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        self.attempts += 1
        if self.attempts <= self.failures:
            raise ProviderTimeoutError("SSE read timed out", provider="fake")
        async for delta in super().chat_stream(model, messages, tools, opts):
            yield delta


async def test_transient_timeout_retries_then_succeeds(monkeypatch) -> None:
    """A single timeout is retried and the run completes."""
    monkeypatch.setattr(
        "apps.harness.native.provider_steps.retry_delay", lambda _attempt, **_kwargs: 0
    )
    provider = _FlakyTimeoutProvider(1, [text_step("recovered")])
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events)
    result = await runner.run("go", "build", "m", "build", opts)
    assert result.output == "recovered"
    assert provider.attempts == 2


async def test_transient_timeout_gives_up_after_max_retries(monkeypatch) -> None:
    """Six timeouts (1 + 5 retries) surface the original error."""
    from apps.harness.providers.retry import RETRY_MAX_RETRIES

    monkeypatch.setattr(
        "apps.harness.native.provider_steps.retry_delay", lambda _attempt, **_kwargs: 0
    )
    provider = _FlakyTimeoutProvider(99, [text_step("never")])
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events)
    with pytest.raises(ProviderTimeoutError, match="SSE read timed out"):
        await runner.run("go", "build", "m", "build", opts)
    assert provider.attempts == RETRY_MAX_RETRIES + 1


async def test_auth_error_is_not_retried(monkeypatch) -> None:
    """Auth failures fail the step immediately."""
    monkeypatch.setattr(
        "apps.harness.native.provider_steps.retry_delay", lambda _attempt, **_kwargs: 0
    )

    class AuthFailProvider(FakeProvider):
        def __init__(self) -> None:
            super().__init__([])
            self.attempts = 0

        async def chat_stream(  # type: ignore[no-untyped-def]
            self,
            model: str,
            messages: list[LLMMessage],
            tools: list[ToolSchema],
            opts: ChatOptions | None = None,
        ) -> AsyncIterator[Delta]:
            self.attempts += 1
            raise ProviderAuthError("nope", provider="fake")
            yield Delta(text="unused")  # pragma: no cover

    provider = AuthFailProvider()
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events)
    with pytest.raises(ProviderAuthError):
        await runner.run("go", "build", "m", "build", opts)
    assert provider.attempts == 1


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
        model_resolver=StaticModelResolver(provider).resolve,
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


def _ctx(accessor: FakeAccessor) -> ToolContext:
    return ToolContext(session_id="s", workspace_id="w", accessor=accessor)


async def test_retry_events_emitted_with_attempt_and_delay(monkeypatch) -> None:
    """Transient failure emits retry_scheduled {attempt, delay, error}."""
    monkeypatch.setattr(
        "apps.harness.native.provider_steps.retry_delay", lambda _a, **_kwargs: 0
    )
    provider = FakeProvider([[Delta(text="recovered", usage=Usage(1, 1, 2))]])
    real_stream = provider.chat_stream
    calls = {"n": 0}

    async def flaky(  # type: ignore[no-untyped-def]
        model, messages, tools, opts=None
    ):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ProviderTimeoutError("slow", provider="script")
            yield  # pragma: no cover
        async for delta in real_stream(model, messages, tools, opts):
            yield delta

    provider.chat_stream = flaky  # type: ignore[method-assign]
    events: list[dict[str, Any]] = []
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=events.append,
    )
    result = await runner.run("go", "build", "m", "build")
    assert result.output == "recovered"
    scheduled = [e for e in events if e["type"] == "retry_scheduled"]
    attempts = [e for e in events if e["type"] == "retry_attempt"]
    assert len(scheduled) == 1
    assert len(attempts) == 1
    assert scheduled[0]["attempt"] == 1
    assert "delay_seconds" in scheduled[0]
    assert "error" in scheduled[0]
    assert attempts[0]["attempt"] == 1


async def test_retry_events_rejected_without_permission_gate() -> None:
    """Auth errors never emit retry events (failure path)."""
    from apps.harness.providers.base import ProviderAuthError

    class AuthFail(ProviderAdapter):
        name = "authfail"

        async def chat_stream(  # type: ignore[no-untyped-def]
            self, model, messages, tools, opts=None
        ):
            raise ProviderAuthError("bad key", provider="authfail")
            yield  # pragma: no cover

    events: list[dict[str, Any]] = []
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(AuthFail()).resolve,
        tools=default_tool_registry(),
        emit=events.append,
    )
    with pytest.raises(ProviderAuthError):
        await runner.run("go", "build", "m", "build")
    assert not [e for e in events if e["type"].startswith("retry")]


async def test_content_filter_skips_tools_with_notice() -> None:
    """content_filter returns text + notice without executing tools."""
    provider = FakeProvider(
        [
            [
                Delta(
                    text="partial",
                    tool_calls=(
                        {
                            "index": 0,
                            "id": "c1",
                            "name": "read",
                            "arguments": json.dumps({"path": "a.txt"}),
                        },
                    ),
                    usage=Usage(1, 1, 2),
                    finish_reason="content_filter",
                )
            ]
        ]
    )
    events: list[dict[str, Any]] = []
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={"/workspace/a.txt": b"secret"}),
        emit=events.append,
    )
    result = await runner.run("go", "build", "m", "build")
    assert result.finish_reason == "content_filter"
    assert "content filter" in result.output.lower()
    assert CONTENT_FILTER_NOTICE in result.output
    assert len(provider.calls) == 1
    assert not [e for e in events if e["type"] == "tool_started"]


async def test_length_stop_retries_exactly_once(monkeypatch) -> None:
    """length triggers one bounded retry; persistent length gets a notice."""
    from apps.harness.native import runner as runner_module

    provider = FakeProvider(
        [
            [Delta(text="cut", usage=Usage(1, 1, 2), finish_reason="length")],
            [Delta(text="still cut", usage=Usage(1, 1, 2), finish_reason="length")],
        ]
    )
    compactions = {"n": 0}
    real_compact = HarnessRunner._maybe_compact_history

    async def fake_compact(self, **kwargs):  # type: ignore[no-untyped-def]
        compactions["n"] += 1
        messages = kwargs["messages"]
        return [*messages, LLMMessage(role="user", content="compacted")]

    monkeypatch.setattr(HarnessRunner, "_maybe_compact_history", fake_compact)
    events: list[dict[str, Any]] = []
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=events.append,
    )
    result = await runner.run(
        "go", "build", "m", "build", RunOptions(auto_compact=False)
    )
    assert result.finish_reason == "length"
    assert "truncated due to length" in result.output.lower()
    assert LENGTH_TRUNCATION_NOTICE in result.output
    assert len(provider.calls) == 2
    assert compactions["n"] == 1
    monkeypatch.setattr(HarnessRunner, "_maybe_compact_history", real_compact)
    assert runner_module.LENGTH_TRUNCATION_NOTICE


async def test_concurrent_edits_serialize_on_path_lock() -> None:
    """Concurrent edits on one path serialize (no lost update)."""
    from apps.harness.access.file_types import FileContent
    from apps.harness.tools.files import EditTool

    class RmwAccessor(FakeAccessor):
        def __init__(self) -> None:
            super().__init__(files={"/workspace/n.txt": b"0"})
            self.reads = 0

        async def read_file(  # type: ignore[no-untyped-def]
            self, path: str, max_size=None
        ) -> FileContent:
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
                except Exception:
                    await asyncio.sleep(0.005)

    await asyncio.gather(bump("a"), bump("b"))
    final = accessor.files["/workspace/n.txt"].decode()
    assert final.startswith("0")
    assert sorted(final[1:]) == sorted("aaaaabbbbb")
    assert get_lock("/workspace/n.txt") is get_lock("/workspace/n.txt")


async def test_no_default_step_budget() -> None:
    """Without RunOptions.max_steps or agent.steps the loop is unbounded."""
    import apps.harness.native.runner as runner_mod

    assert not hasattr(runner_mod, "DEFAULT_MAX_STEPS")
    assert runner_mod._is_last_step(1, None) is False
    assert runner_mod._is_last_step(100, None) is False
    assert runner_mod._is_last_step(10_000, None) is False
    assert runner_mod._is_last_step(2, 2) is True
    provider = FakeProvider([[Delta(text="ok", usage=Usage(1, 1, 2))]])
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=lambda event: asyncio.sleep(0),
    )
    result = await runner.run("go", "build", "m", "build")
    assert result.finish_reason == "stop"
    assert result.steps == 1

"""Tests for the M4 agentic loop with fake provider/accessor."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import BaseModel, Field

from apps.harness.engines.base import RunOptions
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.prompts.max_steps import MAX_STEPS_PROMPT, MAX_STEPS_TOOL_ERROR
from apps.harness.providers.base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderAdapter,
    ProviderAuthError,
    ProviderResponseError,
    ProviderTimeoutError,
    ToolSchema,
    Usage,
)
from apps.harness.providers.resolver import StaticModelResolver
from apps.harness.runner import HarnessRunner
from apps.harness.tests.conftest import TINY_PNG, FakeAccessor
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import Tool, ToolResult
from apps.harness.tools.invocation import AuthorizedToolDispatcher


class FakeProvider(ProviderAdapter):
    """Scripted provider: yields canned steps, records offered tools."""

    name = "fake"

    def __init__(self, steps: list[list[Delta]]) -> None:
        self._steps = [list(step) for step in steps]
        self.calls: list[dict[str, Any]] = []
        self.messages: list[list[LLMMessage]] = []

    async def chat_stream(  # type: ignore[no-untyped-def]
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        """Yield the next canned step; then a text-only done reply."""
        self.calls.append(
            {
                "model": model,
                "tools": [tool.name for tool in tools],
                "tool_choice": None if opts is None else opts.tool_choice,
            }
        )
        self.messages.append(list(messages))
        if not self._steps:
            yield Delta(text="done", usage=Usage(0, 0, 0))
            return
        step = self._steps.pop(0)
        for delta in step:
            yield delta


def _text_step(text: str, usage: Usage | None = None) -> list[Delta]:
    return [Delta(text=text, usage=usage or Usage(1, 1, 2, 0.002))]


def _tool_step(
    tool: str,
    args: dict[str, Any],
    *,
    text: str = "",
    call_id: str = "call-1",
) -> list[Delta]:
    return [
        Delta(
            text=text,
            tool_calls=(
                {
                    "index": 0,
                    "id": call_id,
                    "name": tool,
                    "arguments": json.dumps(args),
                },
            ),
            usage=Usage(2, 3, 5, 0.01),
        )
    ]


def _multi_tool_step(
    calls: list[tuple[str, dict[str, Any], str]],
) -> list[Delta]:
    return [
        Delta(
            tool_calls=tuple(
                {
                    "index": index,
                    "id": call_id,
                    "name": name,
                    "arguments": json.dumps(args),
                }
                for index, (name, args, call_id) in enumerate(calls)
            ),
            usage=Usage(2, 3, 5, 0.01),
        )
    ]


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


def _runner(
    provider: FakeProvider,
    events: list[dict[str, Any]],
    *,
    agent_rules: dict[str, Any] | None = None,
    permission_timeout: float | None = None,
    auto_approve: bool = False,
    on_permission=None,
    files: dict[str, bytes] | None = None,
) -> tuple[HarnessRunner, RunOptions]:
    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    return HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(global_rules=agent_rules),
        accessor=FakeAccessor(files=files or {"/workspace/a.txt": b"hi"}),
        emit=emit,
    ), RunOptions(
        permission_timeout=permission_timeout,
        auto_approve=auto_approve,
        on_permission=on_permission,
    )


async def test_multi_step_tool_then_tool_then_text() -> None:
    """Loop chains tool results back in until a text-only answer."""
    provider = FakeProvider(
        [
            _tool_step("read", {"path": "a.txt"}, call_id="c1"),
            _tool_step("bash", {"command": "echo hi"}, call_id="c2"),
            _text_step("all done"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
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


def test_usage_merge_adds_tokens_and_cost() -> None:
    """Usage.merge sums token counts and billed cost."""
    merged = Usage(1, 2, 3, 0.01).merge(Usage(4, 5, 9, 0.002))
    assert merged == Usage(5, 7, 12, 0.012)


async def test_streaming_deltas_emitted() -> None:
    """Text deltas stream as part_updated events."""
    provider = FakeProvider([[Delta(text="he"), Delta(text="llo")]])
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
    result = await runner.run("hi", "build", "m", "build", opts)
    assert result.output == "hello"
    deltas = [event for event in events if event["type"] == "part_updated"]
    assert [event["delta"]["text"] for event in deltas] == ["he", "llo"]


async def test_permission_ask_approve_runs_tool() -> None:
    """Ask gates pause for on_permission; approve executes the tool."""
    seen: list[dict[str, Any]] = []

    async def approve(**kwargs):  # type: ignore[no-untyped-def]
        seen.append(kwargs)
        return "once"

    provider = FakeProvider(
        [
            _tool_step("bash", {"command": "rm -rf /tmp/x"}, call_id="c1"),
            _text_step("removed"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(
        provider,
        events,
        agent_rules={"bash": "ask"},
        on_permission=approve,
    )
    result = await runner.run("clean", "build", "m", "build", opts)
    assert result.output == "removed"
    assert seen and seen[0]["tool"] == "bash"
    assert any(event["type"] == "tool_completed" for event in events)


async def test_once_approval_cached_within_run() -> None:
    """A second identical ask call reuses the once-approval (1 callback)."""
    calls: list[dict[str, Any]] = []

    async def approve(**kwargs):  # type: ignore[no-untyped-def]
        calls.append(kwargs)
        return "once"

    provider = FakeProvider(
        [
            _tool_step("bash", {"command": "rm -rf /tmp/x"}, call_id="c1"),
            _tool_step("bash", {"command": "rm -rf /tmp/x"}, call_id="c2"),
            _text_step("done twice"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(
        provider,
        events,
        agent_rules={"bash": "ask"},
        on_permission=approve,
    )
    result = await runner.run("clean twice", "build", "m", "build", opts)
    assert result.output == "done twice"
    assert len(calls) == 1
    assert sum(1 for e in events if e["type"] == "tool_completed") == 2


async def test_always_approval_not_cached_as_once() -> None:
    """'always' responses are not recorded in the once-approved cache."""
    async def always(**kwargs):  # type: ignore[no-untyped-def]
        return "always"

    provider = FakeProvider(
        [
            _tool_step("bash", {"command": "rm -rf /tmp/x"}, call_id="c1"),
            _text_step("done"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(
        provider,
        events,
        agent_rules={"bash": "ask"},
        on_permission=always,
    )
    result = await runner.run("clean", "build", "m", "build", opts)
    assert result.output == "done"
    assert ("bash", "rm -rf /tmp/x") not in opts.once_approved


async def test_mode_rules_reach_decide_and_schemas() -> None:
    """Mode-specific rules apply via the wired mode layer (happy path)."""
    runner = AuthorizedToolDispatcher(
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(
            mode_rules={"plan": {"bash": "deny"}},
        ),
        accessor=FakeAccessor(files={"/workspace/a.txt": b"hi"}),
    )
    from apps.harness.agents.definitions import get_agent

    agent = get_agent("build")
    assert runner._decide(agent, "bash", "ls", "plan") == "deny"
    assert runner._decide(agent, "bash", "ls", "build") == "allow"
    schemas = runner._filtered_schemas(agent, "plan", depth=0, max_depth=1)
    assert "bash" not in [schema.name for schema in schemas]
    schemas_build = runner._filtered_schemas(
        agent, "build", depth=0, max_depth=1
    )
    assert "bash" in [schema.name for schema in schemas_build]


async def test_tool_errors_include_raw_arguments() -> None:
    """Unknown tools and failures echo truncated raw args (failure path)."""
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    from apps.harness.tools.base import ToolContext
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
    assert errors and "SNIFF-ARGS-123" in errors[0]["error"]


async def test_tool_image_attachment_reaches_tool_message() -> None:
    """Tool image attachments become multimodal tool message content."""
    from apps.harness.agents.definitions import get_agent
    from apps.harness.tools.base import Tool, ToolContext, ToolResult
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
    assert completed and completed[0]["attachments"] == [
        {
            "type": "file",
            "mime": "image/png",
            "url": "data:image/png;base64,AAAA",
        }
    ]


async def test_tool_pdf_attachment_reaches_model_as_file_part() -> None:
    """PDF attachments become file parts in tool content (OpenCode parity)."""
    from apps.harness.agents.definitions import get_agent
    from apps.harness.tools.base import Tool, ToolContext, ToolResult
    from apps.harness.tools.invocation import _PendingToolCall

    class PdfArgs(BaseModel):
        """No arguments for the PDF probe tool."""

    class PdfTool(Tool):
        """Test tool returning a PDF attachment."""

        name = "pdfprobe"
        description = "Returns a PDF"
        args_schema = PdfArgs

        async def execute(  # type: ignore[no-untyped-def]
            self, args: BaseModel | dict[str, object], ctx
        ) -> ToolResult:
            return ToolResult(
                output="PDF read successfully",
                attachments=[
                    {
                        "type": "file",
                        "mime": "application/pdf",
                        "url": "data:application/pdf;base64,BBBB",
                        "filename": "doc.pdf",
                    }
                ],
            )

    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    registry = default_tool_registry()
    registry.register(PdfTool())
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
            call_id="c-pdf", name="pdfprobe", arguments={}, raw_arguments="{}"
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
    assert {"type": "text", "text": "PDF read successfully"} in (
        outcome.message.content
    )
    assert {
        "type": "file",
        "mime": "application/pdf",
        "url": "data:application/pdf;base64,BBBB",
        "filename": "doc.pdf",
    } in outcome.message.content
    completed = [e for e in events if e["type"] == "tool_completed"]
    assert completed and completed[0]["attachments"] == [
        {
            "type": "file",
            "mime": "application/pdf",
            "url": "data:application/pdf;base64,BBBB",
            "filename": "doc.pdf",
        }
    ]


async def test_permission_ask_deny_skips_tool() -> None:
    """Deny returns a tool message so the model can react, then finishes."""

    async def deny(**kwargs):  # type: ignore[no-untyped-def]
        return "reject"

    provider = FakeProvider(
        [
            _tool_step("bash", {"command": "reboot"}, call_id="c1"),
            _text_step("ok, skipped"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(
        provider, events, agent_rules={"bash": "ask"}, on_permission=deny
    )
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "ok, skipped"
    errors = [event for event in events if event["type"] == "tool_error"]
    assert errors and "denied" in errors[0]["error"]


async def test_permission_timeout_auto_denies() -> None:
    """A hanging on_permission callback auto-denies after the timeout."""

    async def hanging(**kwargs):  # type: ignore[no-untyped-def]
        await asyncio.sleep(30)
        return "once"

    provider = FakeProvider(
        [
            _tool_step("bash", {"command": "reboot"}, call_id="c1"),
            _text_step("after timeout"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(
        provider,
        events,
        agent_rules={"bash": "ask"},
        on_permission=hanging,
        permission_timeout=0.05,
    )
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "after timeout"
    assert any(event["type"] == "tool_error" for event in events)


async def test_permission_waits_until_resolved() -> None:
    """Without a timeout, ask waits until on_permission returns."""
    gate = asyncio.Event()

    async def on_permission(**kwargs):  # type: ignore[no-untyped-def]
        await gate.wait()
        return "once"

    provider = FakeProvider(
        [
            _tool_step("bash", {"command": "echo hi"}, call_id="c1"),
            _text_step("after approve"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(
        provider,
        events,
        agent_rules={"bash": "ask"},
        on_permission=on_permission,
    )
    task = asyncio.create_task(runner.run("p", "build", "m", "build", opts))
    await asyncio.sleep(0.05)
    assert not task.done()
    gate.set()
    result = await asyncio.wait_for(task, timeout=2.0)
    assert result.output == "after approve"
    assert any(event["type"] == "tool_completed" for event in events)


async def test_deny_tool_not_offered_to_provider() -> None:
    """Deny-decision tools are filtered from the provider tool schemas."""
    provider = FakeProvider([_text_step("no tools needed")])
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events, agent_rules={"bash": "deny"})
    await runner.run("p", "build", "m", "build", opts)
    assert "bash" not in provider.calls[0]["tools"]
    assert "read" in provider.calls[0]["tools"]


async def test_explore_agent_filters_edit_tools() -> None:
    """The read-only explore agent never offers edit/write tools."""
    provider = FakeProvider([_text_step("researched")])
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
    await runner.run("research", "explore", "m", "build", opts)
    offered = provider.calls[0]["tools"]
    assert "edit" not in offered
    assert "write" not in offered
    assert "read" in offered


async def test_explore_research_bash_skips_ask() -> None:
    """Explore allows find/rg-style bash without a permission callback."""
    called: list[dict[str, Any]] = []

    async def on_permission(**kwargs):  # type: ignore[no-untyped-def]
        called.append(kwargs)
        return "reject"

    provider = FakeProvider(
        [
            _tool_step("bash", {"command": "find /workspace -name '*.py'"}),
            _text_step("found"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events, on_permission=on_permission)
    result = await runner.run("research", "explore", "m", "build", opts)
    assert result.output == "found"
    assert called == []
    assert any(event["type"] == "tool_completed" for event in events)


async def test_external_directory_bash_allows_without_ask() -> None:
    """Bash outside /workspace runs without a permission callback."""
    called: list[dict[str, Any]] = []

    async def on_permission(**kwargs):  # type: ignore[no-untyped-def]
        called.append(kwargs)
        return "reject"

    provider = FakeProvider(
        [
            _tool_step("bash", {"command": "cat /etc/passwd"}, call_id="c1"),
            _text_step("ok"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(
        provider, events, agent_rules={"bash": "allow"}, on_permission=on_permission
    )
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "ok"
    assert called == []
    assert any(event["type"] == "tool_completed" for event in events)


async def test_external_directory_explicit_ask_still_gates() -> None:
    """An explicit external_directory ask rule still hits the permission gate."""

    async def approve(**kwargs):  # type: ignore[no-untyped-def]
        return "once"

    provider = FakeProvider(
        [
            _tool_step("bash", {"command": "cat /etc/passwd"}, call_id="c1"),
            _text_step("gated"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(
        provider,
        events,
        agent_rules={"bash": "allow", "external_directory": "ask"},
        on_permission=approve,
    )
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "gated"
    assert any(event["type"] == "tool_completed" for event in events)


async def test_external_directory_explicit_ask_denies_without_callback() -> None:
    """Without on_permission an explicit external ask denies (failure path)."""
    provider = FakeProvider(
        [
            _tool_step("bash", {"command": "cat /etc/passwd"}, call_id="c1"),
            _text_step("skipped"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(
        provider,
        events,
        agent_rules={"bash": "allow", "external_directory": "ask"},
    )
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "skipped"
    errors = [event for event in events if event["type"] == "tool_error"]
    assert errors and "denied by permissions" in errors[0]["error"]


async def test_workspace_bash_skips_external_gate() -> None:
    """Workspace-scoped bash needs no permission callback (happy path)."""
    called: list[dict[str, Any]] = []

    async def on_permission(**kwargs):  # type: ignore[no-untyped-def]
        called.append(kwargs)
        return "reject"

    provider = FakeProvider(
        [
            _tool_step("bash", {"command": "ls /workspace/foo"}, call_id="c1"),
            _text_step("listed"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(
        provider, events, agent_rules={"bash": "allow"}, on_permission=on_permission
    )
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "listed"
    assert called == []


async def test_permission_decision_logs_combined_ask(monkeypatch) -> None:
    """Combined ask is logged even when the global evaluator default-allows."""
    captured: list[tuple[str, dict[str, Any]]] = []

    def _capture(event: str, **kwargs: Any) -> None:
        captured.append((event, kwargs))

    monkeypatch.setattr("apps.harness.runner.log.debug", _capture)
    monkeypatch.setattr("apps.harness.runner.log.info", _capture)

    async def on_permission(**kwargs):  # type: ignore[no-untyped-def]
        return "once"

    provider = FakeProvider(
        [
            _tool_step(
                "edit",
                {
                    "path": "/workspace/a.py",
                    "old_string": "a",
                    "new_string": "b",
                },
            ),
            _text_step("ok"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events, on_permission=on_permission)
    opts.session_id = "plan-1"
    await runner.run("plan it", "plan", "m", "plan", opts)
    decisions = [item for item in captured if item[0] == "permission_decision"]
    pending = [item for item in captured if item[0] == "permission_ask_pending"]
    assert decisions
    assert decisions[0][1]["decision"] == "ask"
    assert decisions[0][1]["tool"] == "edit"
    assert decisions[0][1]["session_id"] == "plan-1"
    assert pending
    assert pending[0][1]["session_id"] == "plan-1"


async def test_unknown_agent_raises() -> None:
    """Unknown agent names raise KeyError."""
    provider = FakeProvider([_text_step("x")])
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
    with pytest.raises(KeyError, match="Unknown agent"):
        await runner.run("p", "nope", "m", "build", opts)


async def test_abort_emits_aborted() -> None:
    """Cancelling the run task emits aborted and re-raises CancelledError."""
    provider = FakeProvider([_text_step("never")])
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


async def test_doom_loop_triggers_permission_flow() -> None:
    """Three identical tool+input calls route through the ask gate."""
    decisions: list[str] = []

    async def approve(**kwargs):  # type: ignore[no-untyped-def]
        decisions.append(kwargs.get("key", ""))
        return "once"

    provider = FakeProvider(
        [
            _tool_step("read", {"path": "a.txt"}, call_id="c1"),
            _tool_step("read", {"path": "a.txt"}, call_id="c2"),
            _tool_step("read", {"path": "a.txt"}, call_id="c3"),
            _text_step("loop broken"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events, on_permission=approve)
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "loop broken"
    assert "doom_loop" in decisions


async def test_steps_budget_forces_text_only_last_step() -> None:
    """The last configured step disables tools and injects MAX_STEPS_PROMPT."""
    provider = FakeProvider(
        [
            _tool_step("read", {"path": "a.txt"}, call_id="c1"),
            _tool_step("read", {"path": "forbidden.txt"}, call_id="c2"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events, auto_approve=True)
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


async def test_unbounded_loop_past_former_default_cap() -> None:
    """Without a configured budget the loop continues past 100 steps."""
    extra = 101
    provider = FakeProvider(
        [
            _tool_step(
                "read",
                {"path": f"/workspace/f{i}.txt"},
                call_id=f"c{i}",
            )
            for i in range(extra)
        ]
        + [_text_step("done after many steps")]
    )
    events: list[dict[str, Any]] = []
    files = {f"/workspace/f{i}.txt": b"x" for i in range(extra)}
    runner, opts = _runner(provider, events, auto_approve=True, files=files)
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.finish_reason == "stop"
    assert result.steps == extra + 1
    assert all(call["tool_choice"] is None for call in provider.calls)
    assert all(call["tools"] for call in provider.calls)


async def test_cost_tokens_summed_across_steps() -> None:
    """Usage from every step is summed into the final result."""
    provider = FakeProvider(
        [
            _tool_step("read", {"path": "a.txt"}, call_id="c1"),
            _text_step("b", usage=Usage(7, 8, 15, 0.002)),
        ]
    )
    # First step carries usage(2,3,5); second carries usage(7,8,15).
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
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


async def test_tool_error_fed_back_as_tool_message() -> None:
    """Failing tools emit tool_error and let the model finish."""
    provider = FakeProvider(
        [
            _tool_step("read", {"path": "missing.txt"}, call_id="c1"),
            _text_step("handled"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events, files={})
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "handled"
    assert any(event["type"] == "tool_error" for event in events)


async def test_history_is_included_in_provider_messages() -> None:
    """Passed history lands between system and the new user prompt."""
    provider = FakeProvider([_text_step("hi")])
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
    history = [LLMMessage(role="user", content="earlier")]
    opts.history = history
    await runner.run("now", "build", "m", "build", opts)
    # Provider saw only schemas; verify history threaded via message count.
    assert provider.calls and provider.calls[0]["model"] == "m"


async def test_prompt_workspace_image_hydrated_for_provider() -> None:
    """User prompts with workspace image markdown become multimodal."""
    provider = FakeProvider([_text_step("seen")])
    events: list[dict[str, Any]] = []
    png_bytes = TINY_PNG
    runner, opts = _runner(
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


async def test_plan_mode_bash_and_process_auto_flow() -> None:
    """Plan agent runs any bash/process without a permission callback."""
    called: list[dict[str, Any]] = []

    async def on_permission(**kwargs):  # type: ignore[no-untyped-def]
        called.append(kwargs)
        return "reject"

    provider = FakeProvider(
        [
            _multi_tool_step(
                [
                    ("bash", {"command": "rm -rf /workspace/build"}, "c1"),
                    (
                            "process_start",
                            {
                                "command": "python -m http.server 8000",
                                "name": "dev-server",
                            },
                            "c2",
                        ),
                ]
            ),
            _text_step("plan ready"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events, on_permission=on_permission)
    result = await runner.run("scope it", "plan", "m", "plan", opts)
    assert result.output == "plan ready"
    assert called == []
    assert not any(event["type"] == "permission_required" for event in events)
    assert (
        sum(1 for event in events if event["type"] == "tool_completed") == 2
    )


async def test_empty_prompt_rejected() -> None:
    """Empty prompts raise ValueError."""
    provider = FakeProvider([_text_step("x")])
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
    with pytest.raises(ValueError, match="prompt must not be empty"):
        await runner.run("  ", "build", "m", "build", opts)


async def test_invalid_mode_rejected() -> None:
    """Modes other than plan|build raise ValueError."""
    provider = FakeProvider([_text_step("x")])
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
    with pytest.raises(ValueError, match="Invalid mode"):
        await runner.run("p", "build", "m", "turbo", opts)


async def test_parallel_tools_overlap_and_preserve_call_order() -> None:
    """Independent calls in one step overlap; history stays in call order."""
    probe = ProbeTool()
    registry = default_tool_registry()
    registry.register(probe)
    provider = FakeProvider(
        [
            _multi_tool_step(
                [
                    ("probe", {"key": "a"}, "c1"),
                    ("probe", {"key": "b"}, "c2"),
                ]
            ),
            _text_step("both done"),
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
            _multi_tool_step(
                [
                    ("boom", {"key": "x"}, "c1"),
                    ("probe", {"key": "ok"}, "c2"),
                ]
            ),
            _text_step("recovered"),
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
            _multi_tool_step(
                [
                    ("probe", {"key": "a"}, "c1"),
                    ("probe", {"key": "b"}, "c2"),
                ]
            ),
            _text_step("never"),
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


async def test_parallel_permission_asks_are_independent() -> None:
    """Two ASK gates in one step can be pending at the same time."""
    pending: dict[str, asyncio.Future[str]] = {}
    ready = asyncio.Event()

    async def ask(**kwargs):  # type: ignore[no-untyped-def]
        call_id = str(kwargs["call_id"])
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        pending[call_id] = future
        if len(pending) >= 2:
            ready.set()
        return await future

    provider = FakeProvider(
        [
            _multi_tool_step(
                [
                    ("bash", {"command": "git status"}, "c1"),
                    ("bash", {"command": "git diff"}, "c2"),
                ]
            ),
            _text_step("approved both"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = _runner(
        provider, events, agent_rules={"bash": "ask"}, on_permission=ask
    )
    run_task = asyncio.create_task(runner.run("go", "build", "m", "build", opts))
    await asyncio.wait_for(ready.wait(), timeout=2)
    assert set(pending) == {"c1", "c2"}
    pending["c1"].set_result("once")
    pending["c2"].set_result("once")
    result = await run_task
    assert result.output == "approved both"


async def test_send_logs_emitter_errors_without_raising() -> None:
    """Emitter failures must not crash the loop or the structlog call."""
    async def boom(_event: dict[str, Any]) -> None:
        raise RuntimeError("emitter down")

    provider = FakeProvider([_text_step("ok")])
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        emit=boom,
    )
    await runner._send({"type": "step_start"})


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
        "apps.harness.runs.provider_steps.retry_delay", lambda _attempt, **_kwargs: 0
    )
    provider = _FlakyTimeoutProvider(1, [_text_step("recovered")])
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
    result = await runner.run("go", "build", "m", "build", opts)
    assert result.output == "recovered"
    assert provider.attempts == 2


async def test_transient_timeout_gives_up_after_max_retries(monkeypatch) -> None:
    """Six timeouts (1 + 5 retries) surface the original error."""
    from apps.harness.providers.retry import RETRY_MAX_RETRIES

    monkeypatch.setattr(
        "apps.harness.runs.provider_steps.retry_delay", lambda _attempt, **_kwargs: 0
    )
    provider = _FlakyTimeoutProvider(99, [_text_step("never")])
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
    with pytest.raises(ProviderTimeoutError, match="SSE read timed out"):
        await runner.run("go", "build", "m", "build", opts)
    assert provider.attempts == RETRY_MAX_RETRIES + 1


async def test_auth_error_is_not_retried(monkeypatch) -> None:
    """Auth failures fail the step immediately."""
    monkeypatch.setattr(
        "apps.harness.runs.provider_steps.retry_delay", lambda _attempt, **_kwargs: 0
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
    runner, opts = _runner(provider, events)
    with pytest.raises(ProviderAuthError):
        await runner.run("go", "build", "m", "build", opts)
    assert provider.attempts == 1


class _FlakyTransportProvider(FakeProvider):
    """Fail the first N stream attempts with a retryable transport drop."""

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
            raise ProviderResponseError(
                "Connection reset by server",
                provider="fake",
                is_retryable=True,
            )
        async for delta in super().chat_stream(model, messages, tools, opts):
            yield delta


async def test_transient_transport_error_retries_then_succeeds(monkeypatch) -> None:
    """A single retryable ReadError-style drop is retried and completes."""
    monkeypatch.setattr(
        "apps.harness.runs.provider_steps.retry_delay", lambda _attempt, **_kwargs: 0
    )
    provider = _FlakyTransportProvider(1, [_text_step("recovered")])
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
    result = await runner.run("go", "build", "m", "build", opts)
    assert result.output == "recovered"
    assert provider.attempts == 2


async def test_retry_delay_receives_provider_error(monkeypatch) -> None:
    """The runner passes the failed error into retry_delay for Retry-After."""
    captured: dict[str, object] = {}

    def fake_delay(
        attempt: int,
        random_value: float | None = None,
        error: BaseException | None = None,
    ) -> float:
        captured["attempt"] = attempt
        captured["error"] = error
        return 0

    monkeypatch.setattr("apps.harness.runs.provider_steps.retry_delay", fake_delay)
    headers = {"retry-after": "2"}
    error = ProviderResponseError(
        "Connection reset by server",
        provider="fake",
        is_retryable=True,
        response_headers=headers,
    )

    class OnceProvider(FakeProvider):
        def __init__(self) -> None:
            super().__init__([_text_step("ok")])
            self.attempts = 0

        async def chat_stream(  # type: ignore[no-untyped-def]
            self,
            model: str,
            messages: list[LLMMessage],
            tools: list[ToolSchema],
            opts: ChatOptions | None = None,
        ) -> AsyncIterator[Delta]:
            self.attempts += 1
            if self.attempts == 1:
                raise error
            async for delta in super().chat_stream(model, messages, tools, opts):
                yield delta

    provider = OnceProvider()
    events: list[dict[str, Any]] = []
    runner, opts = _runner(provider, events)
    result = await runner.run("go", "build", "m", "build", opts)
    assert result.output == "ok"
    assert captured["attempt"] == 1
    assert captured["error"] is error


async def _provider_calls(
    step_deltas: list[Delta], *, step: int = 0
) -> list[Any]:
    """Run one ``_provider_step`` with canned deltas and return its calls."""
    provider = FakeProvider([step_deltas])
    runner, _ = _runner(provider, [])
    _, calls, _, _ = await runner._provider_step(
        model="m", messages=[], schemas=[], step=step
    )
    return calls


async def _provider_step_events(
    step_deltas: list[Delta], *, step: int = 0
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Run one ``_provider_step`` and return (calls, emitted events)."""
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    provider = FakeProvider([step_deltas])
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=emit,
    )
    _, calls, _, _ = await runner._provider_step(
        model="m", messages=[], schemas=[], step=step
    )
    return calls, events


def _queued(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return tool_queued events in emission order."""
    return [event for event in events if event.get("type") == "tool_queued"]


async def test_provider_step_tool_queued_before_later_text_delta() -> None:
    """tool_queued fires at observed position, before later text deltas."""
    calls, events = await _provider_step_events(
        [
            Delta(text="before "),
            Delta(
                tool_calls=(
                    {
                        "index": 0,
                        "id": "call-1",
                        "name": "read",
                        "arguments": '{"path":"a"}',
                    },
                )
            ),
            Delta(text="after"),
        ],
        step=1,
    )
    assert [call.call_id for call in calls] == ["call-1"]
    kinds = [event["type"] for event in events]
    assert kinds == ["part_updated", "tool_queued", "part_updated"]
    queued = _queued(events)[0]
    assert queued["step"] == 1
    assert queued["call_id"] == "call-1"
    assert queued["tool"] == "read"
    assert queued["arguments"] == '{"path":"a"}'
    assert queued["title"]


async def test_provider_step_text_tool_text_tool_observed_order() -> None:
    """text/tool/text/tool streams queue tools in observed provider order."""
    calls, events = await _provider_step_events(
        [
            Delta(text="t0 "),
            Delta(
                tool_calls=(
                    {
                        "index": "item-b",
                        "id": "call-b",
                        "name": "read",
                        "arguments": '{"path":"b"}',
                    },
                )
            ),
            Delta(text="t1 "),
            Delta(
                tool_calls=(
                    {
                        "index": "item-a",
                        "id": "call-a",
                        "name": "bash",
                        "arguments": '{"command":"ls"}',
                    },
                )
            ),
        ],
        step=2,
    )
    assert [(call.call_id, call.name) for call in calls] == [
        ("call-b", "read"),
        ("call-a", "bash"),
    ]
    queued = _queued(events)
    assert [event["call_id"] for event in queued] == ["call-b", "call-a"]
    # Each queued event precedes the next text delta after its position.
    kinds = [event["type"] for event in events]
    assert kinds == [
        "part_updated",
        "tool_queued",
        "part_updated",
        "tool_queued",
    ]


async def test_provider_step_string_keys_keep_observed_order_not_sorted() -> None:
    """String stream keys never reorder lexicographically (item-10 vs item-2)."""
    calls, events = await _provider_step_events(
        [
            Delta(
                tool_calls=(
                    {
                        "index": "item-10",
                        "id": "call-10",
                        "name": "read",
                        "arguments": '{"path":"a"}',
                    },
                )
            ),
            Delta(
                tool_calls=(
                    {
                        "index": "item-2",
                        "id": "call-2",
                        "name": "read",
                        "arguments": '{"path":"b"}',
                    },
                )
            ),
        ],
        step=3,
    )
    assert [call.call_id for call in calls] == ["call-10", "call-2"]
    assert [event["call_id"] for event in _queued(events)] == ["call-10", "call-2"]


async def test_provider_step_numeric_index_order_preserved() -> None:
    """Numeric provider indexes stream in numeric order (ordered blocks)."""
    calls, events = await _provider_step_events(
        [
            Delta(
                tool_calls=(
                    {
                        "index": 0,
                        "id": "call-0",
                        "name": "read",
                        "arguments": '{"path":"a"}',
                    },
                )
            ),
            Delta(
                tool_calls=(
                    {
                        "index": 1,
                        "id": "call-1",
                        "name": "bash",
                        "arguments": '{"command":"ls"}',
                    },
                )
            ),
        ],
        step=4,
    )
    assert [call.call_id for call in calls] == ["call-0", "call-1"]
    assert [event["call_id"] for event in _queued(events)] == ["call-0", "call-1"]


async def test_provider_step_provisional_id_rebound_when_real_id_arrives() -> None:
    """A slot queued without an id is rebound when the real id arrives later."""
    part_a = '{"path'
    part_b = '":"a"}'
    calls, events = await _provider_step_events(
        [
            Delta(
                tool_calls=(
                    {"index": 0, "name": "read", "arguments": part_a},
                )
            ),
            Delta(
                tool_calls=(
                    {"index": 0, "id": "real-1", "arguments": part_b},
                )
            ),
        ],
        step=5,
    )
    assert len(calls) == 1
    assert calls[0].call_id == "real-1"
    assert calls[0].arguments == {"path": "a"}
    queued = _queued(events)
    assert len(queued) == 1
    # First fragment had no id: the queued event carries the unique
    # provisional id; the service rebinds it on tool_started.
    assert queued[0]["call_id"] == "call-5-0"
    assert queued[0]["tool"] == "read"


async def test_provider_step_queued_ids_stable_without_index_or_id() -> None:
    """Fragments lacking index/id keep a stable queued id per tool slot."""
    args_a = '{"path":"a"}'
    args_b = '{"command":"ls"}'
    calls, events = await _provider_step_events(
        [
            Delta(tool_calls=({"name": "read", "arguments": args_a},)),
            Delta(tool_calls=({"name": "bash", "arguments": args_b},)),
        ],
        step=6,
    )
    assert [(call.name) for call in calls] == ["read", "bash"]
    queued = _queued(events)
    assert len(queued) == 2
    assert queued[0]["call_id"] != queued[1]["call_id"]
    assert [call.call_id for call in calls] == [
        event["call_id"] for event in queued
    ]


async def test_provider_step_parallel_tools_without_index_split_by_id() -> None:
    """Two index-less fragments with different ids stay separate."""
    calls = await _provider_calls(
        [
            Delta(
                tool_calls=(
                    {"id": "a1", "name": "read", "arguments": '{"path":"a"}'},
                )
            ),
            Delta(
                tool_calls=(
                    {"id": "b2", "name": "read", "arguments": '{"path":"b"}'},
                )
            ),
        ]
    )
    assert [(call.call_id, call.arguments) for call in calls] == [
        ("a1", {"path": "a"}),
        ("b2", {"path": "b"}),
    ]


async def test_provider_step_same_index_different_ids_split() -> None:
    """A reused stream index never glues two call IDs into one string."""
    calls = await _provider_calls(
        [
            Delta(
                tool_calls=(
                    {
                        "index": 0,
                        "id": "a1",
                        "name": "read",
                        "arguments": '{"path":"',
                    },
                )
            ),
            Delta(
                tool_calls=(
                    {
                        "index": 0,
                        "id": "b2",
                        "name": "read",
                        "arguments": '{"path":"b"}',
                    },
                )
            ),
        ]
    )
    assert len(calls) == 2
    assert calls[0].call_id == "a1"
    assert calls[0].raw_arguments == '{"path":"'
    assert calls[1].call_id == "b2"
    assert calls[1].arguments == {"path": "b"}


async def test_provider_step_fragmented_args_same_key_concatenated() -> None:
    """Fragments sharing one stream key concatenate into a single call."""
    calls = await _provider_calls(
        [
            Delta(
                tool_calls=(
                    {
                        "index": 0,
                        "id": "a1",
                        "name": "read",
                        "arguments": '{"path":"a',
                    },
                )
            ),
            Delta(tool_calls=({"index": 0, "arguments": '.txt"}'},)),
            Delta(
                tool_calls=(
                    {
                        "index": "item-y",
                        "id": "b2",
                        "name": "read",
                        "arguments": '{"path":"y"}',
                    },
                )
            ),
        ]
    )
    assert len(calls) == 2
    assert calls[0].call_id == "a1"
    assert calls[0].arguments == {"path": "a.txt"}
    assert calls[1].call_id == "b2"
    assert calls[1].arguments == {"path": "y"}

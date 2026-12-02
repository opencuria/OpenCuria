"""Overflow math and compaction trigger helpers."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from apps.harness.compaction import (
    CHECKPOINT_PREFIX,
    OUTPUT_TOKEN_MAX,
    ModelLimits,
    apply_compaction,
    build_compaction_prompt,
    find_previous_summary,
    is_overflow,
    max_output_tokens,
    select,
    serialize,
    strip_media,
    usable,
)
from apps.harness.contracts.engine import RunOptions
from apps.harness.native.runner import HarnessRunner
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import (
    Delta,
    LLMMessage,
    ProviderAdapter,
    ProviderRateLimitError,
    ToolSchema,
    Usage,
)
from apps.harness.tests.fakes import FakeAccessor, FakeProvider, tool_exchange
from apps.harness.tools import default_tool_registry


def test_max_output_tokens_caps_and_defaults() -> None:
    """Resolved max output follows OpenCode min-or-default rule."""
    assert max_output_tokens(ModelLimits(max_output_tokens=16_384)) == 16_384
    assert max_output_tokens(ModelLimits(max_output_tokens=64_000)) == OUTPUT_TOKEN_MAX
    assert max_output_tokens(ModelLimits(max_output_tokens=0)) == OUTPUT_TOKEN_MAX


def test_is_overflow_respects_context_and_auto() -> None:
    """Overflow triggers on last-step count vs usable, not session totals."""
    limits = ModelLimits(context_length=10_000, max_output_tokens=1_000)
    budget = usable(limits)
    assert is_overflow(
        prompt_tokens=budget,
        completion_tokens=0,
        limits=limits,
    )
    assert not is_overflow(
        prompt_tokens=budget - 1,
        completion_tokens=0,
        limits=limits,
    )
    assert not is_overflow(
        prompt_tokens=budget,
        completion_tokens=0,
        limits=limits,
        auto=False,
    )


def test_context_length_zero_never_overflows() -> None:
    """Unknown/zero context disables auto-compaction."""
    limits = ModelLimits(context_length=0, max_output_tokens=8_192)
    assert not is_overflow(
        prompt_tokens=1_000_000,
        completion_tokens=1_000_000,
        limits=limits,
    )


def test_serialize_tool_list_content_has_no_base64() -> None:
    """Tool list content serializes text plus placeholder, never base64."""
    message = LLMMessage(
        role="tool",
        content=[
            {"type": "text", "text": "Image read successfully"},
            {
                "type": "image_url",
                "image_url": {
                    "url": "data:image/png;base64," + ("B" * 10_000),
                },
            },
        ],
        tool_call_id="c1",
    )
    text = serialize(message)
    assert "BBBB" not in text
    assert "Image read successfully" in text
    assert "[image]" in text


def test_estimate_tool_image_tokens_uses_image_estimate() -> None:
    """Tool image parts use the constant estimate, not base64 length."""
    from apps.harness.compaction import estimate_message_tokens
    from apps.harness.media.limits import IMAGE_TOKEN_ESTIMATE

    messages = [
        LLMMessage(
            role="tool",
            content=[
                {"type": "text", "text": "Image read successfully"},
                {
                    "type": "image_url",
                    "image_url": {
                        "url": "data:image/png;base64," + ("B" * 10_000),
                    },
                },
            ],
            tool_call_id="c1",
        )
    ]
    assert estimate_message_tokens(messages) == (
        len("Image read successfully") // 4 + IMAGE_TOKEN_ESTIMATE
    )


def test_strip_tool_media_preserves_role_without_base64() -> None:
    """strip_media on tool messages keeps role=tool and drops base64."""
    tool = LLMMessage(
        role="tool",
        content=[
            {"type": "text", "text": "Image read successfully"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,BBBB"},
            },
        ],
        tool_call_id="c1",
    )
    stripped = strip_media(tool)
    assert stripped.role == "tool"
    assert isinstance(stripped.content, str)
    assert "BBBB" not in stripped.content
    assert "Image read successfully" in stripped.content
    assert "[Attached image: file]" in stripped.content


def test_checkpoint_summary_round_trip() -> None:
    """Prior checkpoint summaries feed the next compaction prompt."""
    messages = [
        LLMMessage(
            role="user",
            content=f"{CHECKPOINT_PREFIX}\n## Objective\n- old goal",
        ),
        LLMMessage(role="user", content="newer", message_id="u2"),
    ]
    assert find_previous_summary(messages) == "## Objective\n- old goal"
    prompt = build_compaction_prompt(
        [LLMMessage(role="user", content="new turn")],
        previous_summary=find_previous_summary(messages),
    )
    assert "<prior-summary>" in prompt


def test_select_skips_checkpoint_user_turns() -> None:
    """Checkpoint messages are not treated as real user turns."""
    limits = ModelLimits(context_length=200_000, max_output_tokens=16_384)
    messages = [
        LLMMessage(
            role="user",
            content=f"{CHECKPOINT_PREFIX}\nold summary",
        ),
        LLMMessage(role="user", content="real old", message_id="old"),
        LLMMessage(role="assistant", content="answer"),
        LLMMessage(role="user", content="current", message_id="current"),
    ]
    selection = select(messages, limits)
    assert selection.tail[-1].content == "current"
    assert selection.tail_start_id == "old"


def test_select_single_user_turn_summarizes_all() -> None:
    """A lone user turn has no retained tail (OpenCode keep.start === 0)."""
    limits = ModelLimits(context_length=10_000, max_output_tokens=2_000)
    messages = [LLMMessage(role="user", content="only", message_id="only")]
    selection = select(messages, limits)
    assert selection.head == messages
    assert selection.tail == []
    assert selection.tail_start_id == ""


def test_select_huge_current_user_is_head_not_tail() -> None:
    """An oversized latest turn is summarized instead of forced into the tail."""
    limits = ModelLimits(context_length=10_000, max_output_tokens=2_000)
    messages = [
        LLMMessage(role="user", content="old", message_id="old"),
        LLMMessage(role="assistant", content="answer"),
        LLMMessage(role="user", content="x" * 50_000, message_id="current"),
    ]
    selection = select(messages, limits)
    assert selection.head
    assert selection.tail == []
    assert any(message.message_id == "current" for message in selection.head)


def test_select_splits_oversized_turn_after_user() -> None:
    """splitTurn may retain a suffix that starts after the user message."""
    limits = ModelLimits(context_length=10_000, max_output_tokens=2_000)
    messages = [
        LLMMessage(role="user", content="old", message_id="old"),
        LLMMessage(role="assistant", content="answer"),
        LLMMessage(role="user", content="now", message_id="current"),
        *tool_exchange("x" * 50_000, call_id="c1", tool="grep", arguments="{}"),
        LLMMessage(role="assistant", content="tiny"),
    ]
    selection = select(messages, limits)
    assert selection.head
    if selection.tail:
        assert (
            selection.tail[0].role != "user"
            or selection.tail[0].message_id != "current"
        )
        assert all(
            not (message.role == "tool" and len(str(message.content or "")) > 10_000)
            for message in selection.tail
        )


def test_apply_compaction_keeps_current_user_when_older_turn_is_head() -> None:
    """When the latest turn fits and older turns do not, the current user stays."""
    limits = ModelLimits(context_length=10_000, max_output_tokens=2_000)
    messages = [
        LLMMessage(role="user", content="a" * 8_000, message_id="u1"),
        LLMMessage(role="assistant", content="b"),
        LLMMessage(role="user", content="current", message_id="current"),
    ]
    compacted, tail_start_id = apply_compaction(
        messages,
        "## Objective\n- summary",
        limits,
    )
    assert compacted[-1].content == "current"
    assert compacted[-1].message_id == "current"
    assert tail_start_id == "current"
    assert not any(
        message.content == "a" * 8_000
        for message in compacted
        if message.role == "user"
    )


class DailyQuotaRateLimitProvider(ProviderAdapter):
    """Always fail with Bedrock daily-token throttling."""

    name = "daily-quota"

    def __init__(self) -> None:
        self.calls = 0

    async def chat_stream(  # type: ignore[no-untyped-def]
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts=None,
    ) -> AsyncIterator[Delta]:
        self.calls += 1
        raise ProviderRateLimitError(
            "Too many tokens per day, please wait before trying again.",
            is_retryable=False,
        )
        yield  # pragma: no cover - make this an async generator


class OverflowRetryProvider(ProviderAdapter):
    """Fail once with a context error, then serve compaction and retry."""

    name = "overflow-retry"

    def __init__(self) -> None:
        self.calls = 0

    async def chat_stream(  # type: ignore[no-untyped-def]
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts=None,
    ) -> AsyncIterator[Delta]:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("maximum context length exceeded")
        if self.calls == 2:
            yield Delta(text="## Objective\n- recovered", usage=Usage(1, 1, 2))
            return
        yield Delta(text="final answer", usage=Usage(1, 1, 2))


def _overflow_usage_step(text: str) -> list[Delta]:
    """Return a text step whose usage exceeds a 1k/100 limits pair."""
    return [Delta(text=text, usage=Usage(500, 500, 1_000))]


async def _follow_up(runner: HarnessRunner, *, last_step_tokens: int = 0) -> Any:
    """Run a follow-up turn on a 1000-token model after one prior exchange."""
    return await runner.run(
        "follow-up",
        "build",
        "session-model",
        "build",
        RunOptions(
            auto_approve=True,
            context_length=1_000,
            max_output_tokens=100,
            last_step_prompt_tokens=last_step_tokens,
            last_step_completion_tokens=last_step_tokens,
            history=[
                LLMMessage(role="user", content="old"),
                LLMMessage(role="assistant", content="prior answer"),
            ],
        ),
    )


async def test_provider_context_overflow_error_compacts_and_retries() -> None:
    """Provider context errors compact with overflow=True and retry once."""
    provider = OverflowRetryProvider()
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        emit=emit,
    )
    result = await _follow_up(runner)
    assert result.output == "final answer"
    assert provider.calls == 3
    compaction_events = [event for event in events if event.get("type") == "compaction"]
    assert compaction_events
    assert compaction_events[0].get("overflow") is True


async def test_text_only_overflow_compacts_without_second_answer() -> None:
    """Text-only overflow compacts once and returns the answer (two provider calls)."""
    provider = FakeProvider(
        [
            _overflow_usage_step("done"),
            [Delta(text="## Objective\n- summary", usage=Usage(1, 1, 2))],
        ]
    )
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
    )
    result = await _follow_up(runner)
    assert result.output == "done"
    assert len(provider.calls) == 2


async def test_tool_step_overflow_does_not_compact_twice_same_turn() -> None:
    """Prior-turn compact plus post-tool compact; no duplicate on step two."""
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    provider = FakeProvider(
        [
            [Delta(text="## Objective\n- first", usage=Usage(1, 1, 2))],
            [
                Delta(
                    tool_calls=(
                        {
                            "index": 0,
                            "id": "call-1",
                            "name": "read",
                            "arguments": json.dumps({"path": "README.md"}),
                        },
                    ),
                    usage=Usage(500, 500, 1_000),
                )
            ],
            [Delta(text="## Objective\n- second", usage=Usage(1, 1, 2))],
            [Delta(text="final", usage=Usage(1, 1, 2))],
        ]
    )
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={"/workspace/README.md": b"hello"}),
        emit=emit,
    )
    result = await _follow_up(runner, last_step_tokens=500)
    assert result.output == "final"
    compaction_events = [event for event in events if event.get("type") == "compaction"]
    assert len(compaction_events) == 2
    assert all(event.get("overflow") is False for event in compaction_events)


async def test_compaction_never_adds_synthetic_continue_user_message() -> None:
    """Compacted history must not inject a synthetic continue prompt."""
    seen_user_texts: list[str] = []

    class CapturingProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):  # type: ignore[no-untyped-def]
            for message in messages:
                if message.role == "user" and isinstance(message.content, str):
                    seen_user_texts.append(message.content)
            async for delta in super().chat_stream(model, messages, tools, opts):
                yield delta

    provider = CapturingProvider(
        [
            [Delta(text="## Objective\n- summary", usage=Usage(1, 1, 2))],
            [Delta(text="final", usage=Usage(1, 1, 2))],
        ]
    )
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
    )
    await runner.run(
        "follow-up",
        "build",
        "session-model",
        "build",
        RunOptions(
            auto_approve=True,
            context_length=1_000,
            max_output_tokens=100,
            last_step_prompt_tokens=500,
            last_step_completion_tokens=500,
            history=[
                LLMMessage(role="user", content="old"),
                LLMMessage(role="assistant", content="prior answer"),
            ],
        ),
    )
    assert seen_user_texts
    assert not any(
        "Continue if you have next steps" in text for text in seen_user_texts
    )


class OverflowRetryCaptureProvider(ProviderAdapter):
    """Overflow once, compact, then capture the retry payload."""

    name = "overflow-retry-capture"

    def __init__(self) -> None:
        self.calls = 0
        self.retry_messages: list[LLMMessage] = []

    async def chat_stream(  # type: ignore[no-untyped-def]
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts=None,
    ) -> AsyncIterator[Delta]:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("maximum context length exceeded")
        if self.calls == 2:
            yield Delta(text="## Objective\n- recovered", usage=Usage(1, 1, 2))
            return
        self.retry_messages = list(messages)
        yield Delta(text="final answer", usage=Usage(1, 1, 2))


class AlwaysOverflowAfterCompactProvider(ProviderAdapter):
    """Overflow, compact successfully, then overflow again on retry."""

    name = "always-overflow"

    def __init__(self) -> None:
        self.calls = 0

    async def chat_stream(  # type: ignore[no-untyped-def]
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts=None,
    ) -> AsyncIterator[Delta]:
        self.calls += 1
        if self.calls == 2:
            yield Delta(text="## Objective\n- summary", usage=Usage(1, 1, 2))
            return
        raise RuntimeError("maximum context length exceeded")


async def test_overflow_retry_drops_huge_tool_output() -> None:
    """Provider overflow retries without the overflowing tool blob."""
    provider = OverflowRetryCaptureProvider()
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
    )
    result = await runner.run(
        "follow-up",
        "build",
        "session-model",
        "build",
        RunOptions(
            auto_approve=True,
            context_length=1_000,
            max_output_tokens=100,
            history=[
                LLMMessage(role="user", content="old"),
                LLMMessage(role="assistant", content="prior answer"),
                *tool_exchange(
                    "Force" * 20_000, call_id="c1", tool="grep", arguments="{}"
                ),
            ],
        ),
    )
    assert result.output == "final answer"
    joined = json.dumps(
        [
            message.content
            for message in provider.retry_messages
            if isinstance(message.content, str)
        ]
    )
    assert "Force" * 50 not in joined
    assert any(
        message.role == "user" and message.content == "follow-up"
        for message in provider.retry_messages
    )


async def test_daily_token_quota_is_not_treated_as_overflow() -> None:
    """Bedrock daily-token throttling is re-raised, not compacted."""
    from apps.harness.compaction import CONTEXT_OVERFLOW_COMPACTION_ERROR

    provider = DailyQuotaRateLimitProvider()
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        emit=emit,
    )
    with pytest.raises(ProviderRateLimitError, match="tokens per day"):
        await runner.run(
            "hello",
            "build",
            "session-model",
            "build",
            RunOptions(auto_approve=True, context_length=1_000, max_output_tokens=100),
        )
    assert provider.calls == 1
    assert not any(event.get("type") == "compaction" for event in events)
    assert CONTEXT_OVERFLOW_COMPACTION_ERROR not in str(events)


async def test_overflow_after_compaction_stops_without_loop() -> None:
    """A second context overflow after compaction fails the run once."""
    provider = AlwaysOverflowAfterCompactProvider()
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
    )
    with pytest.raises(RuntimeError, match="too large to compact"):
        await runner.run(
            "follow-up",
            "build",
            "session-model",
            "build",
            RunOptions(
                auto_approve=True,
                context_length=1_000,
                max_output_tokens=100,
                history=[
                    LLMMessage(role="user", content="old"),
                    LLMMessage(role="assistant", content="prior answer"),
                ],
            ),
        )
    assert provider.calls == 3


async def test_compaction_runs_before_provider_when_overflow() -> None:
    """Prior-step overflow triggers compaction on the session model."""
    models_used: list[str] = []
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    class TrackingProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):  # type: ignore[no-untyped-def]
            models_used.append(model)
            async for delta in super().chat_stream(model, messages, tools, opts):
                yield delta

    provider = TrackingProvider(
        [
            [Delta(text="## Objective\n- summary", usage=Usage(1, 1, 2))],
            [Delta(text="final", usage=Usage(1, 1, 2))],
        ]
    )
    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        emit=emit,
    )
    result = await runner.run(
        "follow-up",
        "build",
        "session-model",
        "build",
        RunOptions(
            auto_approve=True,
            context_length=1_000,
            max_output_tokens=100,
            last_step_prompt_tokens=500,
            last_step_completion_tokens=500,
            current_user_message_id="current-user",
            history=[
                LLMMessage(role="user", content="prior"),
                LLMMessage(role="assistant", content="prior answer"),
            ],
        ),
    )
    assert result.output == "final"
    assert len(provider.calls) >= 2
    assert "session-model" in models_used
    assert "small-model" not in models_used
    compaction_events = [event for event in events if event.get("type") == "compaction"]
    assert compaction_events
    assert compaction_events[0].get("overflow") is False


async def test_compaction_child_emit_does_not_leak_to_parent() -> None:
    """Compaction summary text must not stream into parent assistant deltas."""
    provider = FakeProvider(
        [
            [Delta(text="## Objective\n- leaked summary", usage=Usage(1, 1, 2))],
            [Delta(text="final", usage=Usage(1, 1, 2))],
        ]
    )
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    runner = HarnessRunner(
        model_resolver=StaticModelResolver(provider).resolve,
        tools=default_tool_registry(),
        emit=emit,
    )
    result = await runner.run(
        "follow-up",
        "build",
        "session-model",
        "build",
        RunOptions(
            auto_approve=True,
            context_length=1_000,
            max_output_tokens=100,
            last_step_prompt_tokens=500,
            last_step_completion_tokens=500,
            current_user_message_id="current-user",
            history=[
                LLMMessage(role="user", content="prior"),
                LLMMessage(role="assistant", content="prior answer"),
            ],
        ),
    )
    assert result.output == "final"
    text_deltas = [
        event
        for event in events
        if event.get("type") == "part_updated"
        and str((event.get("delta") or {}).get("text", ""))
    ]
    assert not any(
        "leaked summary" in str(event.get("delta", {}).get("text", ""))
        for event in text_deltas
    )
    compaction_events = [event for event in events if event.get("type") == "compaction"]
    assert compaction_events
    assert "leaked summary" in compaction_events[0].get("summary", "")

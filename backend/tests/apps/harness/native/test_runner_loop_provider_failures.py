"""Agentic loop retries, refusals and stop reasons of a failing provider."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from apps.harness.contracts.engine import EmitCallback, RunOptions
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import (
    CONTENT_FILTER_NOTICE,
    LENGTH_TRUNCATION_NOTICE,
    HarnessRunner,
)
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
from apps.harness.tools import default_tool_registry
from tests.apps.harness.support.fakes import (
    FakeAccessor,
    FakeProvider,
    text_step,
)
from tests.apps.harness.support.helpers import make_runner
from tests.support.rendered_logs import SECRET, rendered_logs


class _FlakyTimeoutProvider(FakeProvider):
    """Fail the first N stream attempts with a timeout, then succeed."""

    def __init__(
        self,
        failures: int,
        steps: list[list[Delta]],
        message: str = "SSE read timed out",
    ) -> None:
        super().__init__(steps)
        self.failures = failures
        self.attempts = 0
        self.message = message

    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        self.attempts += 1
        if self.attempts <= self.failures:
            raise ProviderTimeoutError(self.message, provider="fake")
        async for delta in super().chat_stream(model, messages, tools, opts):
            yield delta


def _appender(events: list[dict[str, Any]]) -> EmitCallback:
    """An async runner emitter that records every event."""

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    return emit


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

        async def chat_stream(
            self,
            model: str,
            messages: list[LLMMessage],
            tools: list[ToolSchema],
            opts: ChatOptions | None = None,
        ) -> AsyncIterator[Delta]:
            self.attempts += 1
            raise ProviderAuthError("nope", provider="fake")
            yield Delta(text="unused")  # pragma: no cover -- async generator marker

    provider = AuthFailProvider()
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events)
    with pytest.raises(ProviderAuthError):
        await runner.run("go", "build", "m", "build", opts)
    assert provider.attempts == 1


async def test_a_retried_provider_failure_logs_its_type_without_the_text(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "apps.harness.native.provider_steps.retry_delay", lambda _attempt, **_kwargs: 0
    )
    provider = _FlakyTimeoutProvider(
        1, [text_step("recovered")], message=f"upstream said {SECRET}"
    )
    runner, opts = make_runner(provider, [])

    with rendered_logs() as logs:
        result = await runner.run("go", "build", "m", "build", opts)

    assert result.output == "recovered"
    record = logs.assert_type_only("provider_step_retry", "ProviderTimeoutError")
    assert record["attempt"] == 1


async def test_retry_events_emitted_with_attempt_and_delay(monkeypatch) -> None:
    """Transient failure emits retry_scheduled {attempt, delay, error}."""
    monkeypatch.setattr(
        "apps.harness.native.provider_steps.retry_delay", lambda _a, **_kwargs: 0
    )
    provider = FakeProvider([[Delta(text="recovered", usage=Usage(1, 1, 2))]])
    real_stream = provider.chat_stream
    calls = {"n": 0}

    async def flaky(model, messages, tools, opts=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ProviderTimeoutError("slow", provider="script")
            yield  # pragma: no cover -- makes this an async generator
        async for delta in real_stream(model, messages, tools, opts):
            yield delta

    provider.chat_stream = flaky
    events: list[dict[str, Any]] = []
    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=_appender(events),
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

        async def chat_stream(self, model, messages, tools, opts=None):
            raise ProviderAuthError("bad key", provider="authfail")
            yield  # pragma: no cover -- makes this an async generator

    events: list[dict[str, Any]] = []
    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(AuthFail()).resolve),
        tools=default_tool_registry(),
        emit=_appender(events),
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
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={"/workspace/a.txt": b"secret"}),
        emit=_appender(events),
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

    async def fake_compact(self, turn, **kwargs):
        compactions["n"] += 1
        return [*turn.messages, LLMMessage(role="user", content="compacted")]

    monkeypatch.setattr(HarnessRunner, "_maybe_compact_history", fake_compact)
    events: list[dict[str, Any]] = []
    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=_appender(events),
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

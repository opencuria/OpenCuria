"""Observer and cleanup failures of the Claude engine are logged without text."""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.contracts.engine import EventNotStoredError
from apps.harness.engines.claude import engine as claude_engine
from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.tools import default_tool_registry
from tests.apps.harness.support.fakes import FakeAccessor
from tests.support.rendered_logs import SECRET, rendered_logs


async def _failing_emit(event: dict[str, Any]) -> None:
    raise RuntimeError(f"observer quoted {SECRET}")


async def _failing_child(parent_tool_use_id: str, event: dict[str, Any]) -> None:
    raise RuntimeError(f"child observer quoted {SECRET}")


def _unobserved_engine() -> ClaudeEngine:
    """An engine none of whose events is taken."""
    return ClaudeEngine(
        tools=default_tool_registry(),
        accessor=FakeAccessor(),
        observers=EngineObservers(emit=_failing_emit, on_child_event=_failing_child),
    )


async def test_text_that_nobody_took_never_ends_the_run_or_reaches_the_log() -> None:
    engine = _unobserved_engine()

    with rendered_logs() as logs:
        await engine.publish({"type": "text_delta", "text": "hi"})
        await engine.publish({"type": "text_delta"}, parent_tool_use_id="task-1")

    logs.assert_secret_safe("claude_engine_emit_failed")
    kinds = [entry["event_type"] for entry in logs.events("claude_engine_emit_failed")]
    assert kinds == ["text_delta", "text_delta"]
    assert engine._failure is None


@pytest.mark.parametrize("parent", [None, "task-1"])
async def test_a_lost_record_of_what_happened_ends_the_run_once(parent) -> None:
    engine = _unobserved_engine()
    started = {"type": "tool_started", "call_id": "c1"}

    with pytest.raises(EventNotStoredError, match="tool_started") as failure:
        await engine.publish(started, parent_tool_use_id=parent)
    assert engine._failure is failure.value

    # Its cleanup goes on although nobody takes those events either.
    await engine.publish({"type": "tool_error"}, parent_tool_use_id=parent)


async def test_an_unconfirmed_cleanup_after_a_run_error_is_logged_without_text(
    monkeypatch,
) -> None:
    engine = ClaudeEngine(tools=default_tool_registry(), accessor=FakeAccessor())

    async def close(*_args: object) -> BaseException:
        try:
            raise RuntimeError(f"lease close quoted {SECRET}")
        except RuntimeError as exc:
            return exc

    monkeypatch.setattr(engine, "_close_run_process", close)

    with rendered_logs() as logs:
        await engine._release_process(
            claude_engine._RunProcess(DesktopLease(engine.accessor, kind="agent")),
            RuntimeError("run failed"),
        )

    logs.assert_secret_safe("claude_process_cleanup_unconfirmed")

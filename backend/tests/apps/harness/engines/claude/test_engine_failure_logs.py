"""Observer and cleanup failures of the Claude engine are logged without text."""

from __future__ import annotations

from typing import Any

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


async def test_observer_failures_never_abort_the_run_or_log_their_text() -> None:
    engine = ClaudeEngine(
        tools=default_tool_registry(),
        accessor=FakeAccessor(),
        observers=EngineObservers(emit=_failing_emit, on_child_event=_failing_child),
    )

    with rendered_logs() as logs:
        await engine.publish({"type": "text_delta", "text": "hi"})
        await engine.publish({"type": "text_delta"}, parent_tool_use_id="task-1")

    logs.assert_secret_safe("claude_engine_emit_failed")
    assert logs.event("claude_engine_emit_failed")["event_type"] == "text_delta"
    logs.assert_secret_safe("claude_child_event_failed")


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
            claude_engine._RunProcess(), RuntimeError("run failed")
        )

    logs.assert_secret_safe("claude_process_cleanup_unconfirmed")

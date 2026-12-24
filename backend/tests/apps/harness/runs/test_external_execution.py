"""Tests for the durable lifecycle of external engine runs (Claude, Codex)."""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Callable, Coroutine
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from structlog.testing import capture_logs

from apps.harness.access.base import RunnerAccessorError, RuntimeArtifactDamagedError
from apps.harness.engines.claude.errors import ClaudeTranscriptError
from apps.harness.engines.claude.session_store import HarnessClaudeSessionStore
from apps.harness.engines.connections import AuthConfiguration
from apps.harness.engines.external_runtime import ExternalRuntime
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.runs import external_execution
from apps.harness.runs.external_execution import (
    ExternalExecutionPorts,
    execute_external_run,
)
from tests.support.rendered_logs import rendered_logs

SECRET = "sk-ant-oat01-supersecret"


def _ports(**overrides: Any) -> ExternalExecutionPorts:
    fields: dict[str, Any] = {
        field.name: AsyncMock() for field in dataclasses.fields(ExternalExecutionPorts)
    }
    fields.update(
        begin_finalization=Mock(),
        drop_run_tracking=Mock(),
        accessor_factory=None,
        provider_turn_revocation_message=AsyncMock(return_value=None),
    )
    fields.update(overrides)
    return ExternalExecutionPorts(**fields)


def _runtime() -> ExternalRuntime:
    runtime = ExternalRuntime(
        auth=AuthConfiguration(auth_type="oauth", token=SECRET),
        session_store=HarnessClaudeSessionStore(
            session_id=uuid.uuid4(), external_session_id="", project_key=""
        ),
        default_model="sonnet",
        engine_options={},
    )
    runtime.remember_secrets([SECRET])
    return runtime


def _failing_engine(
    error: Exception,
) -> Callable[[Any], Coroutine[Any, Any, None]]:
    async def run(self: Any) -> None:
        self.runtime = _runtime()
        raise error

    return run


async def _execute(ports: ExternalExecutionPorts, engine_id: str = "claude") -> None:
    session = HarnessSession(id=uuid.uuid4(), workspace_id=uuid.uuid4())
    await execute_external_run(
        ports,
        context={},
        engine_id=engine_id,
        session=session,
        prompt="hi",
        history=[],
        assistant=HarnessMessage(id=uuid.uuid4(), session=session),
        organization_id=uuid.uuid4(),
        depth=0,
        max_depth=1,
    )


async def test_an_engine_failure_is_logged_redacted_and_finalized_as_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The secret never reaches the log; the turn is finalized as an error."""
    monkeypatch.setattr(
        external_execution._ExternalRun,
        "run",
        _failing_engine(RuntimeError(f"CLI exited: token {SECRET} rejected")),
    )
    ports = _ports()

    with rendered_logs() as logs:
        await _execute(ports)

    failure = logs.event("external_harness_run_failed")
    assert "CLI exited" in str(failure["error"])
    assert SECRET not in logs.text
    # The frames of the engine failure (its cause) are kept, its text is not.
    logs.assert_secret_safe("external_harness_run_failed", error="_RedactedRunError")
    assert "RuntimeError\n\nThe above exception" in str(failure["exception"])
    finalize = ports.finalize_owned_claude_error
    assert isinstance(finalize, AsyncMock)
    finalize.assert_awaited_once()
    finalize_run = ports.finalize_run
    assert isinstance(finalize_run, AsyncMock)
    finalize_run.assert_not_awaited()
    cleanup = ports.cleanup_session_processes
    assert isinstance(cleanup, AsyncMock)
    assert cleanup.await_args is not None
    assert cleanup.await_args.kwargs["reason"] == "run_finished"


async def test_long_failures_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recorded diagnostic is at most 1000 characters."""
    monkeypatch.setattr(
        external_execution._ExternalRun,
        "run",
        _failing_engine(RuntimeError("x" * 5000)),
    )

    with capture_logs() as logs:
        await _execute(_ports())

    [failure] = [log for log in logs if log["event"] == "external_harness_run_failed"]
    assert len(failure["error"]) == 1000


async def test_a_revoked_account_interrupts_instead_of_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The revocation message replaces the engine's error; the turn is finalized."""
    monkeypatch.setattr(
        external_execution._ExternalRun,
        "run",
        _failing_engine(RuntimeError("401")),
    )
    ports = _ports(
        provider_turn_revocation_message=AsyncMock(return_value="Account revoked")
    )

    with capture_logs() as logs:
        await _execute(ports)

    [failure] = [log for log in logs if log["event"] == "external_harness_run_failed"]
    assert failure["error"] == "Account revoked"
    finalize_run = ports.finalize_run
    assert isinstance(finalize_run, AsyncMock)
    finalize_run.assert_awaited_once()


async def test_public_recovery_errors_are_kept_for_the_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only explicitly public recovery errors become the visible error."""
    seen: list[Any] = []
    original = external_execution._ExternalRun.record_failure

    async def record(self: Any, exc: Exception) -> None:
        await original(self, exc)
        seen.append((self.public_error, self.public_recovery_error))

    monkeypatch.setattr(external_execution._ExternalRun, "record_failure", record)
    monkeypatch.setattr(
        external_execution._ExternalRun,
        "run",
        _failing_engine(ClaudeTranscriptError("Fork the conversation")),
    )

    with capture_logs():
        await _execute(_ports())

    [(public, recovery)] = seen
    assert public == recovery
    assert "Fork the conversation" in public


@pytest.mark.parametrize(
    ("engine_id", "error", "visible"),
    [
        (
            "claude",
            RuntimeArtifactDamagedError("claude-agent"),
            (
                "Claude Code could not be set up in this workspace: its installed "
                "runtime is damaged and could not be replaced. Restart the "
                "workspace and try again."
            ),
        ),
        (
            "codex",
            RuntimeArtifactDamagedError("codex-agent"),
            (
                "Codex could not be set up in this workspace: its installed "
                "runtime is damaged and could not be replaced. Restart the "
                "workspace and try again."
            ),
        ),
        (
            "claude",
            RunnerAccessorError(
                "workspace:artifact_ensure failed: Runtime artifact provisioning failed"
            ),
            "Claude run failed.",
        ),
        ("codex", RuntimeError("internal detail"), "Codex run failed."),
    ],
)
async def test_a_damaged_runtime_is_named_in_the_chat_instead_of_run_failed(
    monkeypatch: pytest.MonkeyPatch, engine_id: str, error: Exception, visible: str
) -> None:
    seen: list[str] = []
    original = external_execution._ExternalRun.record_failure

    async def record(self: Any, exc: Exception) -> None:
        await original(self, exc)
        seen.append(self.public_error)

    monkeypatch.setattr(external_execution._ExternalRun, "record_failure", record)
    monkeypatch.setattr(external_execution._ExternalRun, "run", _failing_engine(error))

    with capture_logs():
        await _execute(_ports(), engine_id)

    assert seen == [visible]


class _UnprintableError(Exception):
    """An engine error whose text cannot be rendered."""

    def __str__(self) -> str:
        raise RuntimeError("str() failed")


async def test_an_unrenderable_failure_propagates_after_teardown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression (BE-2 eac52dac): redaction has no catch-all fallback.

    The redaction error propagates (the run's task boundary logs it) after the
    turn was torn down; it is never logged here with the unredacted cause.
    """
    monkeypatch.setattr(
        external_execution._ExternalRun, "run", _failing_engine(_UnprintableError())
    )
    ports = _ports()

    with capture_logs() as logs, pytest.raises(RuntimeError, match="str\\(\\) failed"):
        await _execute(ports)

    assert "external_harness_run_failed" not in [log["event"] for log in logs]
    finalize = ports.finalize_owned_claude_error
    assert isinstance(finalize, AsyncMock)
    finalize.assert_awaited_once()


def _owned_run(ports: ExternalExecutionPorts, ownership: Any) -> Any:
    session = HarnessSession(id=uuid.uuid4(), workspace_id=uuid.uuid4())
    return external_execution._ExternalRun(
        ports,
        {"ownership": ownership},
        "claude",
        {
            "session": session,
            "prompt": "hi",
            "history": [],
            "assistant": HarnessMessage(id=uuid.uuid4(), session=session),
            "organization_id": uuid.uuid4(),
            "depth": 0,
            "max_depth": 1,
        },
    )


async def test_streamed_text_is_checked_at_its_write_not_per_token() -> None:
    """A guarded run asks for ownership per event, but not per text delta."""
    ownership = AsyncMock()
    run = _owned_run(_ports(), ownership)
    text = {"type": "part_updated", "step": 1, "delta": {"text": "a"}}
    context = {"type": "part_updated", "step": 1, "delta": {"context": {}}}

    await run._emit(text)
    assert ownership.is_current_owner.await_count == 1
    run.context["write_guard"] = run.ensure_current
    await run._emit(text)
    assert ownership.is_current_owner.await_count == 1
    await run._emit(context)
    assert ownership.is_current_owner.await_count == 2


async def test_buffered_text_is_stored_before_the_run_gives_up_its_writes() -> None:
    """Closing fences the run's writes, so its last text must come first."""
    order: list[str] = []
    ownership = AsyncMock()
    ownership.begin_close.side_effect = lambda: order.append("close") or True

    async def settle(_session: HarnessSession) -> None:
        order.append("text")

    run = _owned_run(_ports(settle_stream=settle), ownership)

    await run._on_owner({}, "closing")

    assert order == ["text", "close"]

"""Tests for the durable lifecycle of external engine runs (Claude, Codex)."""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Callable, Coroutine
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from django.db import DataError
from structlog.testing import capture_logs

from apps.harness.access.base import RunnerAccessorError, RuntimeArtifactDamagedError
from apps.harness.contracts.handover import HandoverFailedError
from apps.harness.engines.codex.errors import SIGNED_OUT, CodexRecoveryError
from apps.harness.engines.connections import AuthConfiguration
from apps.harness.engines.external_runtime import ExternalRuntime
from apps.harness.engines.shared.session import SessionRefusedError
from apps.harness.mcp_client.runtime import McpRuntime
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.engine_turns import HarnessEngineRepository
from apps.harness.repositories.run_handover import RunHandoverRepository
from apps.harness.runs import external_execution
from apps.harness.runs.external_execution import (
    ExternalExecutionPorts,
    execute_external_run,
)
from common.exceptions import ConflictError
from tests.apps.harness.runs.external_fixtures import begin_external, employ
from tests.apps.harness.runs.handover_fixtures import office
from tests.apps.harness.support.workers import (
    Office,
    Worker,
    answer_of,
    is_ready,
    pending_question,
    run_of,
)
from tests.support.rendered_logs import rendered_logs

__all__ = ["office"]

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
        _failing_engine(SessionRefusedError("Codex")),
    )

    with capture_logs():
        await _execute(_ports())

    [(public, recovery)] = seen
    assert public == recovery == str(SessionRefusedError("Codex"))


async def test_a_run_that_never_got_its_runtime_still_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An account that has to be reconnected fails before there is an engine."""
    seen: list[Any] = []
    original = external_execution._ExternalRun.record_failure

    async def record(self: Any, exc: Exception) -> None:
        await original(self, exc)
        seen.append((self.runtime, self.public_error, self.retry_at))

    async def run(_self: Any) -> None:
        raise CodexRecoveryError(SIGNED_OUT)

    monkeypatch.setattr(external_execution._ExternalRun, "record_failure", record)
    monkeypatch.setattr(external_execution._ExternalRun, "run", run)

    with capture_logs():
        await _execute(_ports(), "codex")

    assert seen == [(None, SIGNED_OUT, None)]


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


async def test_folders_are_swept_when_another_session_begins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the workspace lacked access to when a chat was deleted goes then."""
    store = Mock(return_value=True)
    monkeypatch.setattr(HarnessEngineRepository, "store_engine_state_if_owner", store)
    sweep = Mock()
    run = _owned_run(_ports(sweep_engine_folders=sweep), AsyncMock())
    first, second = ({"id": str(uuid.uuid4()), "open": True} for _ in range(2))

    await run._on_binding({"session": first})
    await run._on_binding({"session": {**first, "open": False}})
    await run._on_binding({})
    sweep.assert_called_once_with(run.session.workspace_id)
    await run._on_binding({"session": second})
    assert sweep.call_count == 2


async def test_a_run_that_lost_its_chat_binds_no_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Mock(return_value=False)
    monkeypatch.setattr(HarnessEngineRepository, "store_engine_state_if_owner", store)
    run = _owned_run(_ports(), AsyncMock())
    with pytest.raises(ConflictError, match="superseded"):
        await run._on_binding({"session": {"id": "s", "open": True}})
    assert run.session.engine_state == {}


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


# -- a run that moves to another worker


async def test_a_run_goes_on_only_in_the_worker_that_adopted_it() -> None:
    """An adopted run is running already; it must still be this worker's."""
    ownership = AsyncMock()
    ownership.still_owned.return_value = False
    accessors = AsyncMock()
    run = _owned_run(_ports(accessor_factory=accessors), ownership)
    run.turn["resume"] = {"said": ""}

    with pytest.raises(ConflictError, match="superseded"):
        await run.run()

    ownership.start.assert_not_awaited()
    accessors.assert_not_awaited()


async def _asked(office: Office) -> tuple[Worker, HarnessSession, QuestionRequest]:
    """Return a worker, a chat whose external run asks the user there, and what."""
    worker = await office.open()
    chat = await begin_external(office, worker)
    return worker, chat, await pending_question(chat)


def _idle_events(worker: Worker, chat: HarnessSession) -> int:
    """Count how often this worker told the frontend that the chat rests."""
    return sum(
        event.get("status") == "idle" and event["session_id"] == str(chat.id)
        for event in worker.events
    )


@pytest.mark.django_db(transaction=True)
async def test_an_external_run_goes_on_in_the_next_worker(office: Office) -> None:
    script = employ(office, "which?", "and then?")
    old, chat, first = await _asked(office)
    stored = await HarnessSession.objects.aget(id=chat.id)
    session = stored.engine_state["session"]["id"]
    new = await office.open()
    await old.send_away()

    run = await run_of(chat)
    assert await is_ready(chat)
    # Its engine has ended: no runner lease is left for a recovery to end.
    assert (run.lease_id, run.lease_epoch, run.status) == (None, "", "running")
    assert not old.service.is_running(chat.id)
    assert (await answer_of(chat)).session.status == "busy"
    assert _idle_events(old, chat) == 0

    await new.handovers.adopt_ready()
    await new.reply(first, "this")
    second = await pending_question(chat)
    newer = await office.open()
    await new.send_away()
    await newer.handovers.adopt_ready()
    await newer.reply(second, "that")
    answer = await newer.finished(chat)

    assert (answer.content, answer.finish) == ("this.that.", "stop")
    assert answer.session.status == "idle"
    assert answer.session.tokens == {"prompt": 10, "completion": 5, "total": 15}
    assert script.carried == [None, {"said": ""}, {"said": "this."}]
    assert script.sessions == ["", session, session]
    run = await run_of(chat)
    assert (run.status, run.handover_count) == ("completed", 2)
    asked = QuestionRequest.objects.filter(session_id=chat.id).order_by("created_at")
    assert [question.answers async for question in asked] == [[["this"]], [["that"]]]


@pytest.mark.django_db(transaction=True)
async def test_a_question_the_engine_does_not_come_back_to_is_withdrawn(
    office: Office,
) -> None:
    """The model may take another way after the move; nobody waits for the user."""
    employ(office, "which?").remembers = False
    old, chat, asked = await _asked(office)
    new = await office.open()
    await old.send_away()
    await new.handovers.adopt_ready()
    assert (await new.finished(chat)).finish == "stop"
    await asked.arefresh_from_db()
    assert asked.status == "rejected"


async def _assert_failed(
    worker: Worker, chat: HarnessSession, reason: str, status: str
) -> None:
    """The run ended in the worker it could not leave, and the chat says why."""
    answer = await answer_of(chat)
    assert (answer.finish, answer.error) == ("error", str(HandoverFailedError(reason)))
    run = await run_of(chat)
    assert (run.status, run.handover_status) == (status, "")
    assert not worker.service.is_running(chat.id)
    assert not await QuestionRequest.objects.filter(status="pending").aexists()


@pytest.mark.django_db(transaction=True)
async def test_a_run_whose_state_cannot_be_stored_ends_with_a_reason(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    employ(office, "which?")
    old, chat, _asked_for = await _asked(office)
    store = RunHandoverRepository.store_ready

    def refuse(_runs: object) -> None:
        raise DataError("the row is broken")

    monkeypatch.setattr(RunHandoverRepository, "store_ready", staticmethod(refuse))
    with capture_logs() as logs:
        await old.send_away()
    await _assert_failed(old, chat, "its state could not be stored", "error")
    assert _idle_events(old, chat) == 1
    [failure] = [log for log in logs if log["event"] == "external_harness_run_failed"]
    assert "the row is broken" not in failure["error"]

    # The user goes on with the next message, in the same external session.
    monkeypatch.setattr(RunHandoverRepository, "store_ready", staticmethod(store))
    old.handovers.withdraw()
    session = await HarnessSession.objects.aget(id=chat.id)
    assert session.status == "idle"
    await old.service.start_run(session, "again", office.options(chat))
    await old.reply(await pending_question(chat), "this")
    assert (await old.finished(chat)).content == "this."


@pytest.mark.django_db(transaction=True)
async def test_a_run_whose_tools_do_not_close_keeps_its_session(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What may still act for it must have ended before the run goes on elsewhere."""
    employ(office, "which?")
    old, chat, _asked_for = await _asked(office)

    async def stuck(_runtime: McpRuntime) -> None:
        raise RuntimeError("a server does not close")

    monkeypatch.setattr(McpRuntime, "aclose", stuck)
    with capture_logs():
        await old.send_away()
    await _assert_failed(old, chat, "its tools could not be closed", "closing")
    # The recovery ends the run once the workspace confirms that nothing is left.
    assert (await HarnessSession.objects.aget(id=chat.id)).status == "busy"


@pytest.mark.django_db(transaction=True)
async def test_a_stop_overtakes_an_external_run_on_its_way_out(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    employ(office, "which?")
    old, chat, _asked_for = await _asked(office)

    def stopped(_runs: object) -> None:
        old.service.run_registry.request_abort(str(chat.id))
        raise DataError("no")

    monkeypatch.setattr(RunHandoverRepository, "store_ready", staticmethod(stopped))
    await old.send_away()
    answer = await answer_of(chat)
    assert (answer.finish, answer.session.status) == ("aborted", "idle")
    assert (await run_of(chat)).status == "interrupted"

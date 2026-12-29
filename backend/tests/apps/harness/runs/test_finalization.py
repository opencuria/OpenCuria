"""Tests for run settlement: idle status, provider-turn release, summaries, cleanup."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import fields
from typing import Any
from unittest.mock import AsyncMock, Mock

import anyio
import pytest
from asgiref.sync import sync_to_async
from django.db import OperationalError
from structlog.testing import capture_logs
from typing_extensions import override

from apps.harness.engines.runs import RunOwnership
from apps.harness.media.tool_media import ToolMediaStore
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.events import FRONTEND_EVENT_STATUS
from apps.harness.runs.finalization import RunFinalization, RunFinalizationPorts
from apps.harness.runs.state import RunRegistry
from apps.harness.runs.timeline import RunTimeline
from apps.harness.sessions.events import ConversationEvents
from common.database_outages import outlast_outage
from tests.apps.harness.execution.commands_fixtures import move, present, running
from tests.support.rendered_logs import SECRET, rendered_logs

pytestmark = pytest.mark.django_db(transaction=True)

TURN = str(uuid.UUID(int=9))


async def _drop(_event: Any, _data: dict[str, Any], _workspace_id: str) -> None:
    return None


class Timeline(RunTimeline):
    """Records failed parts and tail texts instead of persisting parts."""

    def __init__(self) -> None:
        super().__init__(
            messages=HarnessMessageRepository,
            parts=HarnessPartRepository,
            run_context=lambda _key: {},
            emit=_drop,
            media=ToolMediaStore(None),
        )
        self.calls: list[tuple[Any, ...]] = []

    @override
    async def fail_open_parts(
        self,
        assistant: HarnessMessage,
        *,
        state: str,
        output: str,
        session: HarnessSession | None = None,
    ) -> None:
        self.calls.append(("fail", state, output))

    @override
    async def append_tail_text(
        self, session: HarnessSession, assistant: HarnessMessage, remainder: str
    ) -> None:
        self.calls.append(("tail", remainder))


class Setup:
    def __init__(self, session: HarnessSession) -> None:
        self.session = session
        self.key = str(session.id)
        self.run = running(session, present())
        self.assistant = self.run.assistant_message
        self.assistant.model = "m-1"
        self.assistant.save(update_fields=["model"])
        self.registry = RunRegistry()
        self.context: dict[str, Any] = {
            "session_id": self.key,
            "ownership": RunOwnership(self.run),
        }
        self.registry.attach_context(self.key, self.context)
        self.emitted: list[tuple[Any, dict[str, Any], str]] = []
        self.feeds: list[str] = []
        self.tasks: list[asyncio.Task[object]] = []
        self.leftovers: list[Any] = []
        self.user_abort = False
        self.is_closing = False
        self.timeline = Timeline()
        self.turns = Mock()
        self.turns.add_hold.return_value = True
        self.metadata = Mock(
            is_enabled=AsyncMock(return_value=True), generate_summary=AsyncMock()
        )
        self.roots: dict[str, dict[str, Any]] = {}
        self.values: dict[str, Any] = {
            field.name: Mock() for field in fields(RunFinalizationPorts)
        }
        self.values.update(
            close_steering=Mock(side_effect=lambda _key: self.leftovers),
            closing=lambda: self.is_closing,
            conversation_events=ConversationEvents(emit=self._feed),
            emit_frontend=self._emit,
            finish_provider_hold=AsyncMock(),
            finish_provider_turn=AsyncMock(),
            maybe_finish_provider_monitor=AsyncMock(),
            messages=HarnessMessageRepository,
            metadata=self.metadata,
            process_cleanup=None,
            provider_turn_roots=self.roots,
            provider_turn_service=self.turns,
            run_registry=self.registry,
            session_status_payload=lambda session, status, **extra: {
                "session_id": str(session.id),
                "status": status,
                "model": extra["model"],
            },
            spawn_background=self._spawn,
            timeline=self.timeline,
            user_abort_requested=lambda _session: self.user_abort,
        )

    async def _emit(self, event: Any, data: dict[str, Any], workspace_id: str) -> None:
        self.emitted.append((event, data, workspace_id))

    async def _feed(self, _event: Any, data: dict[str, Any], _workspace: str) -> None:
        self.feeds.append(data["workspace_id"])

    def _spawn(self, coro: Any) -> asyncio.Task[object]:
        task = asyncio.ensure_future(coro)
        self.tasks.append(task)
        return task

    def __getattr__(self, name: str) -> Any:
        return self.values[name]

    @property
    def finalization(self) -> RunFinalization:
        return RunFinalization(RunFinalizationPorts(**self.values))

    async def settle_background(self) -> None:
        while pending := [task for task in self.tasks if not task.done()]:
            await asyncio.gather(*pending)

    def statuses(self) -> list[str]:
        return [data["status"] for _event, data, _workspace in self.emitted]


@pytest.fixture
def setup(harness_session) -> Setup:
    return Setup(harness_session)


async def _child(setup: Setup) -> Setup:
    child = await sync_to_async(HarnessSessionRepository.create)(
        workspace_id=setup.session.workspace_id,
        organization_id=setup.session.organization_id,
        parent_id=setup.session.id,
    )
    return await sync_to_async(Setup)(child)


async def test_a_finished_root_run_goes_idle_and_gets_a_summary(setup) -> None:
    await HarnessSession.objects.filter(id=setup.session.id).aupdate(status="busy")
    setup.context.update(account_ids={"openrouter": "acc"}, initiated_by_id=7)

    await setup.finalization.finalize(setup.session, setup.assistant)
    await setup.settle_background()

    stored = await HarnessSession.objects.aget(id=setup.session.id)
    assert stored.status == "idle"
    assert setup.emitted == [
        (
            FRONTEND_EVENT_STATUS,
            {"session_id": setup.key, "status": "idle", "model": "m-1"},
            str(setup.session.workspace_id),
        )
    ]
    assert setup.feeds == [str(setup.session.workspace_id)]
    setup.finish_provider_turn.assert_awaited_once_with(setup.context)
    setup.metadata.generate_summary.assert_awaited_once_with(
        session_id=setup.session.id,
        assistant_id=setup.assistant.id,
        workspace_id=setup.session.workspace_id,
        organization_id=setup.session.organization_id,
        provider_turn_id=None,
        account_ids={"openrouter": "acc"},
        initiated_by_id=7,
    )
    assert setup.registry.get(setup.key) is None
    setup.forget_run.assert_called_once_with(setup.key)
    setup.schedule_steer_followup.assert_not_called()


async def test_a_finished_child_run_neither_refreshes_the_feed_nor_summarizes(
    setup,
) -> None:
    child = await _child(setup)

    await child.finalization.finalize(child.session, child.assistant)

    assert child.statuses() == ["idle"]
    assert child.feeds == []
    child.metadata.is_enabled.assert_not_awaited()


@pytest.mark.parametrize(("user_abort", "followup"), [(False, True), (True, False)])
async def test_steers_left_over_start_a_followup_unless_the_user_stopped(
    setup, user_abort, followup
) -> None:
    setup.leftovers = ["steer"]
    setup.user_abort = user_abort

    await setup.finalization.finalize(setup.session, setup.assistant)

    if followup:
        setup.schedule_steer_followup.assert_called_once_with(setup.session, ["steer"])
    else:
        setup.schedule_steer_followup.assert_not_called()


async def test_finalize_releases_the_task_only_for_its_owner(setup) -> None:
    other = asyncio.create_task(asyncio.sleep(60))
    setup.registry.ensure(setup.key).task = other

    await setup.finalization.finalize(setup.session, setup.assistant)

    assert setup.registry.get_task(setup.key) is other
    other.cancel()

    owned = await _child(setup)
    current = asyncio.current_task()
    assert current is not None
    owned.registry.ensure(owned.key).task = current
    await owned.finalization.finalize(owned.session, owned.assistant)
    assert owned.registry.get(owned.key) is None


def _turn(
    *,
    active: bool = True,
    cancel_requested: bool = False,
    holders: list[str] | None = None,
) -> ProviderTurn:
    return ProviderTurn(
        active=active, cancel_requested=cancel_requested, holder_tokens=holders or []
    )


async def test_a_revoked_unheld_turn_ends_its_monitor(setup) -> None:
    setup.context["provider_turn_id"] = TURN
    root = {"provider_turn_id": TURN, "root": True}
    setup.roots[TURN] = root
    setup.turns.get.side_effect = [
        _turn(cancel_requested=True),
        _turn(active=False),
    ]

    await setup.finalization.finalize(setup.session, setup.assistant)

    setup.turns.clear_monitor_required.assert_called_once_with(TURN)
    setup.maybe_finish_provider_monitor.assert_awaited_once_with(root)


@pytest.mark.parametrize(
    "state", [_turn(), _turn(cancel_requested=True, holders=["title"])]
)
async def test_a_live_turn_keeps_its_monitor(setup, state) -> None:
    setup.context["provider_turn_id"] = TURN
    setup.turns.get.return_value = state

    await setup.finalization.finalize(setup.session, setup.assistant)

    setup.turns.clear_monitor_required.assert_not_called()
    setup.maybe_finish_provider_monitor.assert_not_awaited()


async def test_finalize_is_shielded_from_a_cancelled_scope(setup) -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    finalizing_during_emit: list[bool] = []

    async def slow_emit(event: Any, data: dict[str, Any], workspace: str) -> None:
        finalizing_during_emit.append(setup.registry.finalizing(setup.key))
        entered.set()
        await release.wait()
        setup.emitted.append((event, data, workspace))

    setup.values["emit_frontend"] = slow_emit
    scope = anyio.CancelScope()

    async def run_in_scope() -> None:
        with scope:
            await setup.finalization.finalize(setup.session, setup.assistant)

    finalizing = asyncio.create_task(run_in_scope())
    await entered.wait()
    scope.cancel()
    await asyncio.sleep(0)
    release.set()
    await finalizing

    # Finalizing runs are never cancelled by the coordinator either.
    assert finalizing_during_emit == [True]
    assert setup.statuses() == ["idle"]
    setup.forget_run.assert_called_once_with(setup.key)


async def test_an_owned_engine_error_publishes_idle_and_releases_the_turn(
    setup,
) -> None:
    setup.context["provider_turn_id"] = TURN
    root = {"provider_turn_id": TURN}
    setup.roots[TURN] = root
    setup.leftovers = ["steer"]

    await setup.finalization.finalize_owned_engine_error(setup.session, setup.assistant)
    await setup.settle_background()

    assert setup.statuses() == ["idle"]
    assert setup.feeds == [str(setup.session.workspace_id)]
    setup.metadata.generate_summary.assert_awaited_once()
    setup.finish_provider_turn.assert_awaited_once_with(setup.context)
    setup.maybe_finish_provider_monitor.assert_awaited_once_with(root)
    setup.drop_run_tracking.assert_called_once_with(setup.key)
    setup.schedule_steer_followup.assert_called_once_with(setup.session, ["steer"])


async def test_an_owned_engine_error_after_a_user_stop_drops_left_over_steers(
    setup,
) -> None:
    setup.leftovers = ["steer"]
    setup.user_abort = True

    await setup.finalization.finalize_owned_engine_error(setup.session, setup.assistant)

    setup.schedule_steer_followup.assert_not_called()
    setup.drop_run_tracking.assert_called_once_with(setup.key)


async def test_an_owned_engine_error_of_a_child_skips_the_summary(setup) -> None:
    child = await _child(setup)

    await child.finalization.finalize_owned_engine_error(child.session, child.assistant)

    child.metadata.is_enabled.assert_not_awaited()
    child.maybe_finish_provider_monitor.assert_awaited_once_with(child.context)


@pytest.mark.parametrize(
    ("user_abort", "finish", "error"),
    [
        (True, "aborted", "aborted by user"),
        (False, "error", "Run interrupted unexpectedly"),
    ],
)
async def test_an_interruption_is_recorded_with_its_cause(
    setup, user_abort, finish, error
) -> None:
    setup.user_abort = user_abort

    with capture_logs() as logs:
        await setup.finalization.record_interruption(
            setup.session, setup.assistant, phase="tools"
        )

    stored = await HarnessMessage.objects.aget(id=setup.assistant.id)
    assert (stored.finish, stored.error) == (finish, error)
    assert stored.completed_at is not None
    assert setup.timeline.calls == [("fail", "error", error)]
    expected = [] if user_abort else [("harness_run_interrupted", "tools")]
    assert [(log["event"], log["phase"]) for log in logs] == expected


@pytest.mark.parametrize(
    ("user_abort", "finish", "error", "status"),
    [
        (True, "aborted", "aborted by user", "interrupted"),
        (False, "error", "Run interrupted unexpectedly", "interrupted"),
    ],
)
async def test_an_unstarted_run_ends_with_its_answer(
    setup, user_abort, finish, error, status
) -> None:
    setup.user_abort = user_abort
    await sync_to_async(HarnessMessageRepository.append_content)(
        setup.assistant, "partial"
    )

    await setup.finalization.finalize_unstarted(setup.session, setup.assistant)

    stored = await HarnessMessage.objects.aget(id=setup.assistant.id)
    assert (stored.finish, stored.error) == (finish, error)
    assert stored.content == "partial"
    await setup.run.arefresh_from_db()
    assert setup.run.status == status
    assert setup.statuses() == ["idle"]


@pytest.mark.parametrize("settle", ["finalize", "finalize_unstarted"])
async def test_a_run_of_another_worker_is_neither_ended_nor_published(
    setup, settle
) -> None:
    """Whoever took it over tells the clients; this process only forgets it."""
    setup.context["provider_turn_id"] = TURN
    setup.leftovers = ["steer"]
    await sync_to_async(move)(setup.run, await sync_to_async(present)(state="draining"))

    with capture_logs() as logs:
        await getattr(setup.finalization, settle)(setup.session, setup.assistant)
    await setup.settle_background()

    await setup.run.arefresh_from_db()
    assert (setup.run.status, setup.run.completed_at) == ("running", None)
    stored = await HarnessMessage.objects.aget(id=setup.assistant.id)
    assert stored.completed_at is None
    assert setup.emitted == []
    assert setup.feeds == []
    setup.forget_provider_turn.assert_called_once_with(setup.context)
    setup.finish_provider_turn.assert_not_awaited()
    setup.schedule_steer_followup.assert_not_called()
    setup.forget_run.assert_called_once_with(setup.key)
    assert setup.registry.get(setup.key) is None
    assert "harness_run_left_to_its_owner" in [log["event"] for log in logs]


async def test_a_run_that_ends_during_a_database_outage_is_still_settled(
    setup, monkeypatch
) -> None:
    monkeypatch.setattr(
        outlast_outage, "__kwdefaults__", {"seconds": 5.0, "interval": 0.001}
    )
    away = OperationalError("the database system is starting up")
    repository = setup.context["ownership"].repository
    finish = Mock(side_effect=[away, away, repository.finish_if_owner])
    monkeypatch.setattr(
        repository, "finish_if_owner", lambda *owner: finish(*owner)(*owner)
    )
    await setup.finalization.finalize(setup.session, setup.assistant)
    await setup.run.arefresh_from_db()
    assert setup.run.completed_at is not None
    assert setup.statuses() == ["idle"]


async def test_a_database_restart_after_the_end_still_publishes_idle(
    setup, monkeypatch
) -> None:
    monkeypatch.setattr(
        outlast_outage, "__kwdefaults__", {"seconds": 5.0, "interval": 0.001}
    )
    away = OperationalError("server closed the connection unexpectedly")
    setup.context["provider_turn_id"] = TURN
    setup.metadata.is_enabled.side_effect = [away, True]
    setup.turns.add_hold.side_effect = [away, True]
    setup.turns.get.side_effect = [
        away,
        _turn(cancel_requested=True),
        _turn(active=False),
    ]
    setup.turns.clear_monitor_required.side_effect = [away, None]

    await setup.finalization.finalize(setup.session, setup.assistant)
    await setup.settle_background()

    assert setup.statuses() == ["idle"]
    setup.metadata.generate_summary.assert_awaited_once()
    setup.maybe_finish_provider_monitor.assert_awaited_once_with(setup.context)


async def test_session_processes_are_stopped_with_their_ids(setup) -> None:
    calls: list[tuple[uuid.UUID, uuid.UUID, str]] = []

    def stop_sync(workspace_id, session_id, *, reason):
        calls.append((workspace_id, session_id, reason))

    async def stop_async(workspace_id, session_id, *, reason):
        calls.append((workspace_id, session_id, reason))

    workspace, session = uuid.uuid4(), uuid.uuid4()
    for cleanup in (stop_sync, stop_async):
        setup.values["process_cleanup"] = cleanup
        await setup.finalization.cleanup_session_processes(
            workspace_id=str(workspace), session_id=str(session), reason="finished"
        )

    assert calls == [(workspace, session, "finished")] * 2


async def test_process_cleanup_is_skipped_without_a_cleanup_or_valid_ids(
    setup,
) -> None:
    await setup.finalization.cleanup_session_processes(
        workspace_id="ws", session_id="s", reason="finished"
    )
    cleanup = Mock()
    setup.values["process_cleanup"] = cleanup

    with capture_logs() as logs:
        await setup.finalization.cleanup_session_processes(
            workspace_id="not-a-uuid", session_id=str(uuid.uuid4()), reason="finished"
        )

    cleanup.assert_not_called()
    assert [(log["event"], log["reason"]) for log in logs] == [
        ("harness_process_cleanup_skipped", "invalid_id")
    ]


async def test_failed_or_interrupted_process_cleanup_is_only_logged(setup) -> None:
    async def failing(*_ids, reason):
        raise RuntimeError("runner offline")

    async def interrupted(*_ids, reason):
        raise asyncio.CancelledError

    with capture_logs() as logs:
        for cleanup in (failing, interrupted):
            setup.values["process_cleanup"] = cleanup
            await setup.finalization.cleanup_session_processes(
                workspace_id=str(uuid.uuid4()),
                session_id=str(uuid.uuid4()),
                reason="error",
            )

    assert [(log["event"], log.get("error_type")) for log in logs] == [
        ("harness_process_cleanup_failed", "RuntimeError"),
        ("harness_process_cleanup_interrupted", None),
    ]


async def test_a_failed_process_cleanup_logs_no_exception_text(setup) -> None:
    async def failing(*_ids, reason):
        raise RuntimeError(f"runner said {SECRET}")

    setup.values["process_cleanup"] = failing
    with rendered_logs() as logs:
        await setup.finalization.cleanup_session_processes(
            workspace_id=str(uuid.uuid4()), session_id=str(uuid.uuid4()), reason="error"
        )

    logs.assert_secret_safe("harness_process_cleanup_failed")
    assert logs.event("harness_process_cleanup_failed")["error_type"] == "RuntimeError"


async def test_a_cancelled_waiter_lets_process_cleanup_finish_first(setup) -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    finished: list[str] = []

    async def slow(*_ids, reason):
        entered.set()
        await release.wait()
        finished.append(reason)

    setup.values["process_cleanup"] = slow
    waiter = asyncio.create_task(
        setup.finalization.cleanup_session_processes(
            workspace_id=str(uuid.uuid4()), session_id=str(uuid.uuid4()), reason="stop"
        )
    )
    await entered.wait()
    waiter.cancel()
    await asyncio.sleep(0)
    assert not waiter.done()
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert finished == ["stop"]


async def test_no_summary_while_closing_after_revocation_or_when_disabled(
    setup,
) -> None:
    finalization = setup.finalization
    setup.is_closing = True
    await finalization.schedule_summary(setup.session, setup.assistant)
    setup.is_closing = False
    setup.context["provider_revocation_message"] = "revoked"
    await finalization.schedule_summary(setup.session, setup.assistant)
    del setup.context["provider_revocation_message"]
    setup.metadata.is_enabled.return_value = False
    await finalization.schedule_summary(setup.session, setup.assistant)

    assert setup.tasks == []
    setup.metadata.is_enabled.assert_awaited_once_with(setup.session.organization_id)


async def test_a_summary_holds_the_answer_snapshot_until_it_is_done(setup) -> None:
    setup.context.update(provider_turn_id=TURN, account_ids={"openai": "a"})

    await setup.finalization.schedule_summary(setup.session, setup.assistant)
    await setup.settle_background()

    holder = setup.turns.add_hold.call_args.args[1]
    assert holder.startswith("summary:")
    setup.turns.add_hold.assert_called_once_with(TURN, holder)
    setup.watch_provider_followup.assert_called_once_with(
        setup.context, setup.tasks[0], holder
    )
    setup.finish_provider_hold.assert_awaited_once_with(TURN, holder)
    assert setup.metadata.generate_summary.await_args.kwargs["provider_turn_id"] == TURN


async def test_no_summary_when_the_snapshot_cannot_be_held(setup) -> None:
    setup.context["provider_turn_id"] = TURN
    setup.turns.add_hold.return_value = False

    await setup.finalization.schedule_summary(setup.session, setup.assistant)

    assert setup.tasks == []


async def test_confirmed_recordings_are_appended_once(setup) -> None:
    path = "/workspace/.opencuria/computeruse/run-1/session.mp4"
    await sync_to_async(HarnessMessageRepository.append_content)(
        setup.assistant, "Done."
    )
    runtime = Mock(finish=AsyncMock(return_value=[path, path]))

    await setup.finalization.finish_recordings(runtime, setup.session, setup.assistant)

    stored = await HarnessMessage.objects.aget(id=setup.assistant.id)
    assert stored.content.startswith("Done.")
    assert stored.content.count(f"![Computer use]({path})") == 1
    assert [call[0] for call in setup.timeline.calls] == ["tail"]


class CountingMessages(HarnessMessageRepository):
    refreshed = 0

    @staticmethod
    @override
    def refresh(message: HarnessMessage) -> HarnessMessage:
        CountingMessages.refreshed += 1
        return HarnessMessageRepository.refresh(message)


async def test_no_recordings_change_nothing(setup) -> None:
    CountingMessages.refreshed = 0
    setup.values["messages"] = CountingMessages
    runtime = Mock(finish=AsyncMock(return_value=[]))

    await setup.finalization.finish_recordings(runtime, setup.session, setup.assistant)

    assert CountingMessages.refreshed == 0
    assert (await HarnessMessage.objects.aget(id=setup.assistant.id)).content == ""
    assert setup.timeline.calls == []

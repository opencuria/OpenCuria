"""Tests for composing the run collaborators of the harness service with its state."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any
from unittest.mock import AsyncMock, Mock

from typing_extensions import override

from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.provider_turns.service import ProviderTurnService
from apps.harness.runs.background_tasks import BackgroundTaskSupervisor
from apps.harness.runs.composition import HarnessCollaborators
from apps.harness.runs.provider_turns import REVOKED_MESSAGE
from apps.harness.services import HarnessService

TURN = str(uuid.UUID(int=3))


def _session(parent: HarnessSession | None = None) -> HarnessSession:
    return HarnessSession(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        parent_id=parent.id if parent is not None else None,
    )


class Turns(ProviderTurnService):
    """Answer snapshots kept in memory."""

    def __init__(self, state: ProviderTurn | None = None) -> None:
        super().__init__()
        self.state = state
        self.finished: list[tuple[str, str]] = []
        self.reason = ""

    @override
    def get(self, turn_id: uuid.UUID | str) -> ProviderTurn | None:
        return self.state

    @override
    def finish_once(self, turn_id: uuid.UUID | str, holder: str) -> bool:
        self.finished.append((str(turn_id), holder))
        return True

    @override
    def cancellation_reason(self, turn_id: uuid.UUID | str) -> str:
        return self.reason

    @override
    def set_monitor_required(self, turn_id: uuid.UUID | str) -> None:
        return None

    @override
    def clear_monitor_required(self, turn_id: uuid.UUID | str) -> None:
        return None


class ClosedSupervisor(BackgroundTaskSupervisor):
    @property
    @override
    def closing(self) -> bool:
        return True


def test_the_service_composes_its_collaborators_over_itself() -> None:
    service = HarnessService()

    assert isinstance(service.collaborators, HarnessCollaborators)
    # Built on use: two reads are separate views over the same state.
    first, second = service.collaborators.steering(), service.collaborators.steering()
    assert first is not second
    assert first.ports.run_registry is second.ports.run_registry is service.run_registry


async def test_collaborators_see_seams_replaced_after_construction() -> None:
    service = HarnessService()
    calls: list[tuple[str, uuid.UUID]] = []

    def first(workspace_id: uuid.UUID, session_id: uuid.UUID, *, reason: str) -> None:
        calls.append(("first", session_id))

    def second(workspace_id: uuid.UUID, session_id: uuid.UUID, *, reason: str) -> None:
        calls.append(("second", session_id))

    session_id = uuid.uuid4()
    for cleanup in (first, second):
        service.process_cleanup = cleanup
        await service.collaborators.finalization().cleanup_session_processes(
            workspace_id=str(uuid.uuid4()), session_id=str(session_id), reason="done"
        )

    assert calls == [("first", session_id), ("second", session_id)]


async def test_summaries_stop_once_the_service_shuts_down() -> None:
    service = HarnessService()
    service.metadata = Mock(is_enabled=AsyncMock(return_value=False))
    finalization = service.collaborators.finalization()
    session = _session()
    assistant = HarnessMessage(id=uuid.uuid4(), session=session)

    await finalization.schedule_summary(session, assistant)
    service.background = ClosedSupervisor()
    await finalization.schedule_summary(session, assistant)

    service.metadata.is_enabled.assert_awaited_once_with(session.organization_id)


def test_an_external_run_marks_its_session_finalizing_in_the_registry() -> None:
    service = HarnessService()
    session = _session()

    ports = service.collaborators.external_execution(session)
    assert not service.run_registry.finalizing(str(session.id))
    ports.begin_finalization()

    assert service.run_registry.finalizing(str(session.id))


async def test_finalization_releases_holders_through_the_services_turns() -> None:
    service = HarnessService()
    turns = Turns(ProviderTurn(active=False))
    service._provider_turns = turns
    monitor = asyncio.create_task(asyncio.sleep(60))
    root = {"provider_turn_id": TURN, "provider_monitor_task": monitor}
    service.provider_turn_roots[TURN] = root
    ports = service.collaborators.finalization().ports

    await ports.finish_provider_turn(
        {"provider_turn_id": TURN, "provider_turn_holder": "run-1"}
    )
    await ports.maybe_finish_provider_monitor(root)

    assert turns.finished == [(TURN, "run-1")]
    assert monitor.cancelling()
    assert service.provider_turn_roots == {}
    await asyncio.gather(monitor, return_exceptions=True)


async def test_revocation_cancels_runs_owned_in_the_shared_registry(
    monkeypatch,
) -> None:
    service = HarnessService()
    turns = Turns(ProviderTurn(active=True, holder_tokens=[]))
    turns.reason = "account_removed"
    service._provider_turns = turns
    reject = AsyncMock()
    monkeypatch.setattr(service.interactions, "reject_sessions", reject)
    root = _session()
    child = _session(parent=root)
    tasks: dict[str, asyncio.Task[Any]] = {}
    for session in (root, child):
        key = str(session.id)
        service.run_registry.attach_context(key, {"provider_turn_id": TURN})
        tasks[key] = asyncio.create_task(asyncio.sleep(60))
        service.run_registry.start_execution(key, tasks[key])
    service.run_registry.link_parent(str(child.id), str(root.id))

    await asyncio.wait_for(
        service.collaborators.provider_turns().monitor_turn(
            session=root,
            context=service.run_registry.get_context(str(root.id)),
            event=asyncio.Event(),
            watched_accounts=set(),
        ),
        timeout=5,
    )

    assert all(task.cancelling() for task in tasks.values())
    assert reject.await_args is not None
    assert reject.await_args.args == ({str(root.id), str(child.id)},)
    assert (
        service.run_registry.get_context(str(child.id))["provider_revocation_message"]
        == REVOKED_MESSAGE
    )
    await asyncio.gather(*tasks.values(), return_exceptions=True)


async def test_projected_subagent_events_reach_the_services_event_sink(
    monkeypatch,
) -> None:
    service = HarnessService()
    sink = AsyncMock()
    monkeypatch.setattr(service, "on_runner_event", sink)
    session = _session()
    assistant = HarnessMessage(id=uuid.uuid4(), session=session)

    await service.collaborators.child_projection().on_root_event(
        session, assistant, {"type": "text", "text": "hi"}
    )

    sink.assert_awaited_once_with(session, assistant, {"type": "text", "text": "hi"})

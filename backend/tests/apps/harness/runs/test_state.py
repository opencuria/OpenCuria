"""Local run ownership remains coherent through admission and cancellation."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import fields
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from typing_extensions import override

from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.run_fence import RunFence
from apps.harness.runs.admission import RunAdmission, RunAdmissionPorts, StoredTurn
from apps.harness.runs.preparation import RunPreparation
from apps.harness.runs.state import ActiveRun, RunPhase, RunRegistry


def _record(registry: RunRegistry, key: str) -> ActiveRun:
    record = registry.get(key)
    assert record is not None
    return record


def _ports(registry: RunRegistry, **overrides: Any) -> RunAdmissionPorts:
    dependencies: dict[str, Any] = {
        field.name: Mock() for field in fields(RunAdmissionPorts)
    }
    dependencies.update(run_registry=registry, **overrides)
    return RunAdmissionPorts(**dependencies)


class _Preparation(RunPreparation):
    """Preparation double that delegates ``prepare`` to a test callable."""

    def __init__(self, prepare: Callable[..., Awaitable[Any]]) -> None:
        self.prepare_call = prepare

    @override
    async def prepare(self, *args: Any, **kwargs: Any) -> Any:
        return await self.prepare_call(*args, **kwargs)


def _session(**fields_: Any) -> HarnessSession:
    """An unsaved session (admission only reads its fields)."""
    return HarnessSession(id=uuid.uuid4(), **fields_)


async def test_admission_transfers_single_owner_and_resets_next_turn() -> None:
    registry = RunRegistry()
    owner = asyncio.current_task()
    assert owner is not None
    registry.begin_admission("session", owner)
    record = _record(registry, "session")
    assert record.admission is owner
    assert record.phase == RunPhase.ADMITTING
    task = asyncio.create_task(asyncio.sleep(0))
    registry.start_execution("session", task)
    assert record.task is task
    assert record.admission is None
    assert registry.get_admission("session") is None
    assert record.phase == RunPhase.RUNNING
    record.begin_finalization()
    assert registry.finalizing("session")
    await task
    registry.release_task("session")
    registry.begin_admission("session", owner)
    assert _record(registry, "session").phase == RunPhase.ADMITTING
    assert not _record(registry, "session").execution_started


async def test_second_live_execution_owner_is_rejected() -> None:
    registry = RunRegistry()
    first = asyncio.create_task(asyncio.sleep(100))
    second = asyncio.create_task(asyncio.sleep(100))
    try:
        registry.start_execution("session", first)
        with pytest.raises(RuntimeError, match="live execution owner"):
            registry.start_execution("session", second)
        assert _record(registry, "session").task is first
    finally:
        first.cancel()
        second.cancel()
        await asyncio.gather(first, second, return_exceptions=True)


def test_cleanup_waits_for_all_record_obligations() -> None:
    registry = RunRegistry()
    registry.link_parent("child", "parent")
    context: dict[str, Any] = {}
    registry.attach_context("child", context)
    registry.request_abort("child")
    assert len(registry.records) == 1
    record = _record(registry, "child")
    assert record.context is context
    assert registry.get_context("child") is context
    assert record.parent_id == "parent"
    assert record.abort_requested
    registry.release_context("child")
    registry.unlink_parent("child")
    assert registry.get("child") is record
    registry.clear_abort("child")
    assert registry.get("child") is None


async def test_preparation_is_owned_before_first_await_and_rejects_duplicate() -> None:
    from common.exceptions import ConflictError

    registry = RunRegistry()
    entered, release = asyncio.Event(), asyncio.Event()

    async def prepare(*args, **kwargs):
        entered.set()
        await release.wait()
        return object()

    admission = RunAdmission(_ports(registry), _Preparation(prepare))
    admission._admit = AsyncMock(return_value="assistant")
    session = _session()
    key = str(session.id)
    task = asyncio.create_task(admission.start(session, "first"))
    await entered.wait()
    assert _record(registry, key).admission is task
    assert _record(registry, key).phase == RunPhase.ADMITTING
    with pytest.raises(ConflictError, match="active run"):
        await admission.start(session, "second")
    release.set()
    assert await task == "assistant"
    assert registry.get(key) is None


async def test_failed_preparation_releases_local_ownership() -> None:
    registry = RunRegistry()
    admission = RunAdmission(
        _ports(registry),
        _Preparation(AsyncMock(side_effect=ValueError("invalid skills"))),
    )
    session = _session()
    with pytest.raises(ValueError, match="invalid skills"):
        await admission.start(session, "first")
    assert registry.get(str(session.id)) is None


async def test_done_execution_owner_fences_readmission_until_cleanup_releases() -> None:
    """A cancelled pre-entry task still owns its shell before its callback runs."""
    from common.exceptions import ConflictError

    registry = RunRegistry()
    session = _session()
    key = str(session.id)
    task = asyncio.create_task(asyncio.sleep(100))
    registry.start_execution(key, task)
    registry.attach_context(key, {"message_id": "old-shell"})
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    record = _record(registry, key)
    assert task.done()
    assert record.is_running
    prepare = AsyncMock()
    admission = RunAdmission(_ports(registry), _Preparation(prepare))
    with pytest.raises(ConflictError, match="active run"):
        await admission.start(session, "replacement")
    prepare.assert_not_awaited()
    record.begin_finalization()
    registry.release_task(key)
    assert record.is_running  # Durable shell cleanup is still outstanding.
    registry.release_context(key)
    assert registry.get(key) is None


async def test_cancelled_reservation_joins_commit_and_releases_persistent_busy() -> (
    None
):
    """Cancelling the coroutine cannot cancel a reservation's database thread."""
    import threading

    from apps.harness.runs.preparation import PreparedRun

    registry = RunRegistry()
    session = _session(workspace_id=uuid.uuid4(), status="idle", last_message_at=None)
    durable_status = {"value": "idle"}
    committed, release = threading.Event(), threading.Event()

    async def finalize_turn(**_outcome):
        durable_status["value"] = "idle"
        return True

    stored = StoredTurn(
        user_message=HarnessMessage(id=uuid.uuid4()),
        assistant=HarnessMessage(id=uuid.uuid4()),
        ownership=Mock(
            fence=RunFence(uuid.uuid4(), uuid.uuid4()), finalize_turn=finalize_turn
        ),
        prior_user_messages=0,
        edit_suffix_ids=[],
    )

    def reserve(*args, **kwargs):
        durable_status["value"] = "busy"
        committed.set()
        if not release.wait(5):
            raise RuntimeError("Test did not release the reservation thread")
        return stored

    prepared = PreparedRun(
        session=session,
        prompt="prompt",
        org_id=uuid.uuid4(),
        workspace_id=str(session.workspace_id),
        run_user_id=None,
        scheduled=False,
        account_ids={},
        max_depth=3,
        depth=0,
        edit_message_id=None,
        client_message_ids=[],
        key=str(session.id),
        engine_id="native",
        inherited_context={},
        skills=NO_MESSAGE_SKILLS,
        edit_model="",
        edit_effort="",
        resolved_model="model",
        resolved_provider="provider",
    )
    admission = RunAdmission(
        _ports(registry, reserve_run=reserve),
        _Preparation(AsyncMock(return_value=prepared)),
    )
    caller = asyncio.create_task(admission.start(session, "prompt"))
    try:
        assert await asyncio.to_thread(committed.wait, 5)
        caller.cancel()
        await asyncio.sleep(0)
        assert not caller.done()
        assert registry.get(str(session.id)) is not None
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert durable_status["value"] == "idle"
        assert registry.get(str(session.id)) is None
    finally:
        release.set()
        await asyncio.gather(caller, return_exceptions=True)

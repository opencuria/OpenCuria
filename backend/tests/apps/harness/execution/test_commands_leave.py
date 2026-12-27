"""Messages a worker leaves for whichever one is active next."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async
from django.db import OperationalError
from django.utils import timezone
from typing_extensions import override

from apps.harness.contracts.runs import StartRunOptions
from apps.harness.contracts.steering import NO_ACTIVE_RUN_CODE
from apps.harness.execution.commands import HarnessCommandClient, RemoteHarnessService
from apps.harness.json_types import JsonObject
from apps.harness.models.commands import HarnessCommand
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.services import HarnessService
from common.exceptions import ConflictError
from tests.apps.harness.engines.claude.service_fixtures import personal_skill
from tests.apps.harness.execution.commands_fixtures import (
    HeldProvider,
    lane_for,
    service_double,
    worker_for,
)
from tests.apps.harness.support.fakes import FakeProvider
from tests.apps.harness.support.helpers import create_session, poll_until

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
async def session(harness_workspace: Any) -> HarnessSession:
    return await sync_to_async(create_session)(harness_workspace)


def _facade(repository: type[Commands] = Commands) -> RemoteHarnessService:
    client = HarnessCommandClient(repository=repository, liveness_interval=0.01)
    return RemoteHarnessService(HarnessService(), client=client)


async def test_a_left_message_needs_no_worker_and_runs_with_the_next_one(session):
    """Nobody can send it again, so later settings do not refuse it."""
    options = StartRunOptions(
        organization_id=session.organization_id, user_id=session.created_by_id
    )
    await _facade().leave_message(session, "one more thing", options)
    request = await HarnessCommand.objects.aget()
    assert request.state == HarnessCommand.State.QUEUED
    await HarnessSession.objects.filter(id=session.id).aupdate(mode="plan")

    service = HarnessService(
        provider_factory=lambda _org: FakeProvider(), emit=AsyncMock()
    )
    worker = worker_for(service)
    await worker.start()
    try:

        async def prompts() -> list[str]:
            messages = HarnessMessage.objects.filter(session=session, role="user")
            return [message.content async for message in messages]

        for _ in range(300):
            if await prompts():
                break
            await asyncio.sleep(0.01)
        await poll_until(lambda: not service.is_running(session.id))
        assert await prompts() == ["one more thing"]
    finally:
        await worker.stop()


async def test_a_message_left_for_a_chat_that_works_already_flows_into_its_turn(
    session,
):
    """The user was quicker with the next prompt than the late steer."""
    provider = HeldProvider()
    service = HarnessService(provider_factory=lambda _org: provider, emit=AsyncMock())
    options = StartRunOptions(user_id=session.created_by_id)
    worker = worker_for(service)
    await worker.start()
    try:
        await _facade().start_run(session, "the next prompt", options)
        await asyncio.wait_for(provider.entered.wait(), 10)
        await _facade().leave_message(session, "one more thing", options)
        await poll_until(
            lambda: (
                [entry.content for entry in service.list_pending_steers(session.id)]
                == ["one more thing"]
            )
        )
        provider.release.set()
        await poll_until(lambda: not service.is_running(session.id))
    finally:
        provider.release.set()
        await worker.stop()
    steers = HarnessPart.objects.filter(message__session=session, type="steer")
    assert [part.output async for part in steers] == ["one more thing"]


@pytest.mark.parametrize("working", [True, False])
async def test_a_skill_deleted_meanwhile_does_not_cost_the_left_message(
    session, harness_workspace, working
):
    skill = sync_to_async(personal_skill)
    kept = await skill(harness_workspace, "Kept", "Be brief.")
    deleted = await skill(harness_workspace, "Deleted", "Be long.")
    owner = harness_workspace.created_by_id
    left = StartRunOptions(user_id=owner, skill_ids=[str(deleted.id), str(kept.id)])
    provider = HeldProvider()
    service = HarnessService(provider_factory=lambda _org: provider, emit=AsyncMock())
    if not working:
        await _facade().leave_message(session, "one more thing", left)
        await sync_to_async(deleted.delete)()
    worker = worker_for(service)
    await worker.start()
    try:
        if working:
            options = StartRunOptions(user_id=owner)
            await _facade().start_run(session, "the next prompt", options)
            await asyncio.wait_for(provider.entered.wait(), 10)
            await sync_to_async(deleted.delete)()
            await _facade().leave_message(session, "one more thing", left)
            await poll_until(lambda: service.list_pending_steers(session.id))
        await asyncio.wait_for(provider.entered.wait(), 10)
        provider.release.set()
        await poll_until(lambda: not service.is_running(session.id))
    finally:
        provider.release.set()
        await worker.stop()
    if working:
        message = await HarnessPart.objects.aget(type="steer")
        text, context = message.output, message.meta["skill_context"]
    else:
        prompt = await HarnessMessage.objects.aget(session=session, role="user")
        text, context = prompt.content, prompt.skill_context
    assert text == "one more thing"
    assert "Be brief." in context
    assert "Be long." not in context


async def test_a_worker_that_stops_during_the_start_leaves_the_message_again(session):
    entered = asyncio.Event()

    async def prepare(*_args: object) -> None:
        entered.set()
        await asyncio.Event().wait()

    lane = await lane_for(
        service_double(
            conversations=SimpleNamespace(get_session=Mock(return_value=session)),
            start_run=AsyncMock(side_effect=prepare),
        )
    )
    lane.start()
    await _facade().leave_message(session, "kept", StartRunOptions())
    await asyncio.wait_for(entered.wait(), 10)
    await lane.stop()
    request = await HarnessCommand.objects.aget()
    assert (request.kind, request.state) == ("start", "queued")


async def test_a_chat_in_no_turn_is_left_alone_before_the_next_start(session):
    """It cleans up behind a turn; a stop of the worker does not wait for that."""
    lane = await lane_for(
        service_double(
            conversations=SimpleNamespace(get_session=Mock(return_value=session)),
            start_run=AsyncMock(side_effect=ConflictError("cleaning up")),
            steer_run=AsyncMock(side_effect=ConflictError("over", NO_ACTIVE_RUN_CODE)),
        )
    )
    await _facade().leave_message(session, "kept", StartRunOptions())
    long_ago = timezone.now() - timedelta(hours=1)
    await HarnessCommand.objects.all().aupdate(created_at=long_ago)
    lane.start()
    await poll_until(lambda: cast("AsyncMock", lane.service.steer_run).await_count == 1)
    await asyncio.sleep(0.05)
    assert lane.busy
    assert cast("AsyncMock", lane.service.start_run).await_count == 1
    await asyncio.wait_for(lane.stop(), 5)
    request = await HarnessCommand.objects.aget()
    assert (request.kind, request.state) == ("start", "queued")


async def test_a_left_message_is_stored_once_although_its_write_is_repeated(session):
    failures = iter([True])

    class Flaky(Commands):
        @classmethod
        @override
        def enqueue_message(
            cls,
            kind: str,
            payload: JsonObject,
            session_id: uuid.UUID,
            client_message_id: uuid.UUID,
        ) -> HarnessCommand:
            row = super().enqueue_message(kind, payload, session_id, client_message_id)
            if next(failures, False):
                raise OperationalError("the connection broke before the answer")
            return row

    await _facade(Flaky).leave_message(session, "kept", StartRunOptions())
    assert await HarnessCommand.objects.acount() == 1

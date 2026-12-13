"""Worker presence and the fate of command requests around it."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from asgiref.sync import sync_to_async
from typing_extensions import override

from apps.harness.execution.commands import HarnessCommandClient
from apps.harness.json_types import JsonObject
from apps.harness.models.commands import (
    HarnessCommand,
    HarnessExecutionHeartbeat,
)
from apps.harness.repositories.commands import (
    ExecutionHeartbeatRepository as Heartbeats,
)
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from common.exceptions import ServiceUnavailableError
from tests.apps.harness.execution.commands_fixtures import (
    claim,
    expire_presence,
    service_double,
    worker_for,
)
from tests.apps.harness.support.helpers import poll_until


def _client(**kwargs) -> HarnessCommandClient:
    return HarnessCommandClient(interval=0.001, liveness_interval=0.01, **kwargs)


async def _wait_for_command() -> HarnessCommand:
    await poll_until(sync_to_async(HarnessCommand.objects.exists))
    return await sync_to_async(HarnessCommand.objects.get)()


@pytest.mark.django_db(transaction=True)
async def test_request_without_worker_is_withdrawn_and_reported_unavailable():
    with pytest.raises(ServiceUnavailableError) as raised:
        await asyncio.wait_for(
            _client().call("abort_computeruse", {"workspace_id": str(uuid.uuid4())}),
            3,
        )
    assert raised.value.code == "execution_unavailable"
    # A later worker must not perform an action the caller was told failed.
    assert not await sync_to_async(HarnessCommand.objects.exists)()


@pytest.mark.django_db(transaction=True)
async def test_queued_request_behind_live_worker_waits_as_backpressure():
    owner = uuid.uuid4()
    await sync_to_async(Heartbeats.beat)(owner)
    call = asyncio.create_task(
        _client().call("abort_computeruse", {"workspace_id": str(uuid.uuid4())})
    )
    try:
        row = await _wait_for_command()
        await asyncio.sleep(0.05)  # Several liveness checks at full capacity.
        assert not call.done()
        assert (await sync_to_async(Commands.get)(row.id)).state == "queued"
        await sync_to_async(Commands.claim)(owner)
        await sync_to_async(Commands.complete)(
            row.id, owner, {"ok": True, "value": ["aborted"]}
        )
        assert await asyncio.wait_for(call, 3) == ["aborted"]
    finally:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)


@pytest.mark.django_db(transaction=True)
async def test_claimed_request_of_crashed_worker_fails_and_stays_for_recovery():
    owner = uuid.uuid4()
    await sync_to_async(Heartbeats.beat)(owner)
    call = asyncio.create_task(
        _client().call("abort_computeruse", {"workspace_id": str(uuid.uuid4())})
    )
    try:
        row = await _wait_for_command()
        await sync_to_async(Commands.claim)(owner)
        await sync_to_async(expire_presence)(owner)
        with pytest.raises(ServiceUnavailableError) as raised:
            await asyncio.wait_for(call, 3)
        assert raised.value.code == "execution_lost"
        # Effects may exist, so only startup recovery may settle this request.
        assert (await sync_to_async(Commands.get)(row.id)).state == "claimed"
    finally:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)


@pytest.mark.django_db(transaction=True)
async def test_claimed_request_of_a_live_worker_keeps_waiting_for_its_reply():
    owner = uuid.uuid4()
    owner_checks: list[bool] = []

    class Presence(Heartbeats):
        @staticmethod
        @override
        def is_alive(owner_id: uuid.UUID | None = None) -> bool:
            alive = Heartbeats.is_alive(owner_id)
            if owner_id == owner:
                owner_checks.append(alive)
            return alive

    await sync_to_async(Heartbeats.beat)(owner)
    call = asyncio.create_task(
        _client(heartbeats=Presence).call(
            "abort_computeruse", {"workspace_id": str(uuid.uuid4())}
        )
    )
    try:
        row = await _wait_for_command()
        await sync_to_async(claim)(owner)
        await poll_until(lambda: len(owner_checks) >= 2)
        assert not call.done()
        assert owner_checks[:2] == [True, True]
        await sync_to_async(Commands.complete)(
            row.id, owner, {"ok": True, "value": ["aborted"]}
        )
        assert await asyncio.wait_for(call, 3) == ["aborted"]
    finally:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)


@pytest.mark.django_db(transaction=True)
async def test_reply_published_just_before_owner_stopped_is_returned():
    owner = uuid.uuid4()
    reads = 0

    class Storage(Commands):
        @staticmethod
        @override
        def enqueue(
            kind: str, payload: JsonObject, session_id: uuid.UUID | None = None
        ) -> HarnessCommand:
            Commands.enqueue(kind, payload, session_id)
            return claim(owner)

        @staticmethod
        @override
        def get(command_id: uuid.UUID) -> HarnessCommand:
            nonlocal reads
            reads += 1
            row = Commands.get(command_id)
            if reads == 1:
                # The owner replies and withdraws presence right after this read.
                Commands.complete(command_id, owner, {"ok": True, "value": ["done"]})
            return row

    client = HarnessCommandClient(
        repository=Storage, interval=0.001, liveness_interval=0
    )
    assert await asyncio.wait_for(
        client.call("abort_computeruse", {"workspace_id": str(uuid.uuid4())}), 3
    ) == ["done"]


@pytest.mark.django_db(transaction=True)
async def test_worker_renews_presence_until_its_commands_are_settled(execution_guards):
    crashed = uuid.uuid4()
    await sync_to_async(Heartbeats.beat)(crashed)
    await sync_to_async(expire_presence)(crashed)
    worker = worker_for(service_double(), execution_guards)
    worker.heartbeat_interval = 0.01
    try:
        await worker.start()
        assert await sync_to_async(Heartbeats.is_alive)(worker.owner_id)
        assert not await sync_to_async(
            HarnessExecutionHeartbeat.objects.filter(owner_id=crashed).exists
        )()

        def beat_at():
            return HarnessExecutionHeartbeat.objects.get(
                owner_id=worker.owner_id
            ).beat_at

        first = await sync_to_async(beat_at)()

        async def renewed() -> bool:
            return await sync_to_async(beat_at)() != first

        await poll_until(renewed, interval=0.005)
        await worker.stop()
        assert not await sync_to_async(Heartbeats.is_alive)()
    finally:
        await worker.stop()

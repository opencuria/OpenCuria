"""Worker presence and the fate of command requests around it."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from asgiref.sync import sync_to_async
from typing_extensions import override

from apps.harness.execution.commands import HarnessCommandClient
from apps.harness.json_types import JsonObject
from apps.harness.models.commands import HarnessCommand
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.repositories.execution_workers import (
    ExecutionWorkerRepository as Workers,
)
from common.exceptions import ServiceUnavailableError
from tests.apps.harness.execution.commands_fixtures import (
    claim,
    expire_presence,
    present,
    running,
)
from tests.apps.harness.support.helpers import create_session, poll_until


def _client(**kwargs) -> HarnessCommandClient:
    return HarnessCommandClient(interval=0.001, liveness_interval=0.01, **kwargs)


async def _wait_for_command() -> HarnessCommand:
    await poll_until(sync_to_async(HarnessCommand.objects.exists))
    return await sync_to_async(HarnessCommand.objects.get)()


@pytest.mark.django_db(transaction=True)
async def test_request_without_worker_is_withdrawn_and_reported_unavailable():
    with pytest.raises(ServiceUnavailableError) as raised:
        await asyncio.wait_for(
            _client().call("abort", {"session_id": str(uuid.uuid4())}),
            3,
        )
    assert raised.value.code == "execution_unavailable"
    # A later worker must not perform an action the caller was told failed.
    assert not await sync_to_async(HarnessCommand.objects.exists)()


@pytest.mark.django_db(transaction=True)
async def test_queued_request_behind_live_worker_waits_as_backpressure():
    owner = await sync_to_async(present)()
    call = asyncio.create_task(
        _client().call("abort", {"session_id": str(uuid.uuid4())})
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
    owner = await sync_to_async(present)()
    call = asyncio.create_task(
        _client().call("abort", {"session_id": str(uuid.uuid4())})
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
    owner = await sync_to_async(present)()
    owner_checks: list[bool] = []

    class Presence(Workers):
        @classmethod
        @override
        def is_alive(cls, owner_id: uuid.UUID | None = None) -> bool:
            alive = Workers.is_alive(owner_id)
            if owner_id == owner:
                owner_checks.append(alive)
            return alive

    call = asyncio.create_task(
        _client(workers=Presence).call("abort", {"session_id": str(uuid.uuid4())})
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
    owner = await sync_to_async(present)()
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
                Workers.leave(owner)
            return row

    client = HarnessCommandClient(
        repository=Storage, interval=0.001, liveness_interval=0
    )
    assert await asyncio.wait_for(
        client.call("abort", {"session_id": str(uuid.uuid4())}), 3
    ) == ["done"]


@pytest.mark.django_db(transaction=True)
async def test_a_request_without_an_active_worker_waits_for_the_runs_owner(
    harness_workspace,
):
    """Nobody admits, but the draining worker that has the run answers a stop."""
    session = await sync_to_async(create_session)(harness_workspace)
    draining = await sync_to_async(present)(state="draining")
    await sync_to_async(running)(session, draining)
    client = _client()
    stop = asyncio.create_task(client.call("abort", {"session_id": str(session.id)}))
    try:
        await _wait_for_command()
        await asyncio.sleep(0.05)
        assert not stop.done()
        with pytest.raises(ServiceUnavailableError) as raised:
            await asyncio.wait_for(
                client.call("start", {"session_id": str(session.id), "prompt": "x"}), 3
            )
        assert raised.value.code == "execution_unavailable"
        row = await sync_to_async(claim)(draining)
        await sync_to_async(Commands.complete)(
            row.id, draining, {"ok": True, "value": "stopped"}
        )
        assert await asyncio.wait_for(stop, 3) == "stopped"
    finally:
        stop.cancel()
        await asyncio.gather(stop, return_exceptions=True)


@pytest.mark.django_db(transaction=True)
async def test_a_paused_worker_makes_requests_wait_instead_of_failing():
    owner = await sync_to_async(present)()
    await sync_to_async(Workers.pause)(60)
    call = asyncio.create_task(
        _client().call("start", {"session_id": str(uuid.uuid4()), "prompt": "x"})
    )
    try:
        await _wait_for_command()
        await asyncio.sleep(0.05)
        assert await sync_to_async(Commands.claim)(owner) is None
        assert not call.done()
        await sync_to_async(Workers.resume)()
        row = await sync_to_async(claim)(owner)
        await sync_to_async(Commands.complete)(
            row.id, owner, {"ok": True, "value": "started"}
        )
        assert await asyncio.wait_for(call, 3) == "started"
    finally:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)

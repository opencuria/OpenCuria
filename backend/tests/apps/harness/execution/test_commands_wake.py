"""Commands and replies travel by wake signal; polling is only the fallback.

Every interval here is far longer than a test may take, so a test passes only
when the signal it is about arrives.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async

from apps.harness.execution.commands import HarnessCommandClient
from apps.harness.execution.worker import WorkerSettings
from apps.harness.models.commands import CONTROL_COMMAND_KINDS, HarnessCommand
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from common.exceptions import ConflictError
from tests.apps.harness.execution.commands_fixtures import (
    claim,
    service_double,
    worker_for,
)
from tests.apps.harness.support.helpers import poll_until

pytestmark = pytest.mark.django_db(transaction=True)

NEVER = 3600.0


def _client() -> HarnessCommandClient:
    return HarnessCommandClient(interval=NEVER, liveness_interval=NEVER)


def _settings(**settings: int) -> WorkerSettings:
    return WorkerSettings(
        start_transport=AsyncMock(),
        stop_transport=AsyncMock(),
        interval=NEVER,
        **settings,
    )


def _resolved_sessions() -> SimpleNamespace:
    return SimpleNamespace(
        get_session=Mock(side_effect=lambda key: SimpleNamespace(id=key))
    )


async def test_a_request_and_its_reply_wake_the_waiting_side(execution_guards) -> None:
    """An idle worker takes a request at once, and its waiter the reply."""
    session_id = uuid.uuid4()
    service = service_double(
        conversations=_resolved_sessions(),
        abort_run=AsyncMock(return_value=SimpleNamespace(id=session_id)),
        run_registry=SimpleNamespace(records={}),
    )
    worker = worker_for(service, execution_guards, settings=_settings())
    await worker.start()
    try:
        for _ in range(3):
            reply = await asyncio.wait_for(
                _client().call("abort", {"session_id": str(session_id)}), 5
            )
            assert reply == str(session_id)
    finally:
        await worker.stop()


async def test_a_finished_command_frees_its_place_for_the_next(
    execution_guards,
) -> None:
    """A start that waited for capacity is taken when another one ends."""
    gate = asyncio.Event()

    async def held(*_args: object, **_kwargs: object) -> SimpleNamespace:
        await gate.wait()
        return SimpleNamespace(id=uuid.uuid4())

    start_run = AsyncMock(side_effect=held)
    service = service_double(
        conversations=_resolved_sessions(),
        start_run=start_run,
        run_registry=SimpleNamespace(records={}),
    )
    worker = worker_for(service, execution_guards, settings=_settings(max_admissions=1))
    await worker.start()
    try:
        calls = [
            asyncio.create_task(
                _client().call(
                    "start", {"session_id": str(uuid.uuid4()), "prompt": "hello"}
                )
            )
            for _ in range(2)
        ]
        await poll_until(lambda: start_run.await_count == 1)
        assert start_run.await_count == 1
        gate.set()
        await asyncio.wait_for(asyncio.gather(*calls), 5)
        assert start_run.await_count == 2
    finally:
        gate.set()
        await worker.stop()


async def test_a_stop_answers_the_start_it_supersedes() -> None:
    """The waiter of a start that never ran learns it from the stop's claim."""
    payload = {"session_id": str(uuid.uuid4())}
    start = asyncio.create_task(_client().call("start", {**payload, "prompt": "hello"}))
    try:
        await poll_until(sync_to_async(HarnessCommand.objects.exists))
        await sync_to_async(Commands.enqueue)("abort", dict(payload))
        # The admission lane is full, so the stop overtakes the start.
        await sync_to_async(claim)(uuid.uuid4(), allowed_kinds=CONTROL_COMMAND_KINDS)

        with pytest.raises(ConflictError):
            await asyncio.wait_for(start, 5)
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)

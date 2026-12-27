"""A client that sends a message again gets the outcome of the first request."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import sync_to_async

from apps.harness.contracts.runs import EditOptions, StartRunOptions
from apps.harness.execution.commands import HarnessCommandClient, RemoteHarnessService
from apps.harness.models.commands import HarnessCommand
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.services import HarnessService
from common.exceptions import ConflictError, ServiceUnavailableError
from tests.apps.harness.execution.commands_fixtures import (
    HeldProvider,
    claim,
    present,
    worker_for,
)
from tests.apps.harness.support.helpers import create_session, poll_until

pytestmark = pytest.mark.django_db(transaction=True)


def _api(message_id: uuid.UUID) -> RemoteHarnessService:
    """An API process that sends the message *message_id* of a client."""
    client = HarnessCommandClient(interval=0.001, liveness_interval=0.05)
    return RemoteHarnessService(HarnessService(), client=client).for_message(message_id)


@dataclass
class Phone:
    """A client whose message waits in a chat for the worker."""

    session: HarnessSession
    message_id: uuid.UUID = field(default_factory=uuid.uuid4)

    def send(self) -> asyncio.Task[HarnessMessage]:
        options = StartRunOptions(organization_id=self.session.organization_id)
        return asyncio.create_task(
            _api(self.message_id).start_run(self.session, "hello", options)
        )

    async def requests(self) -> int:
        return await HarnessCommand.objects.acount()

    async def prompts(self) -> list[str]:
        messages = HarnessMessage.objects.filter(session=self.session, role="user")
        return [message.content async for message in messages]


@pytest.fixture
async def phone(harness_workspace: Any) -> Phone:
    return Phone(await sync_to_async(create_session)(harness_workspace))


@pytest.fixture
async def provider() -> AsyncIterator[HeldProvider]:
    """A live worker whose provider does not answer yet."""
    held = HeldProvider()
    service = HarnessService(provider_factory=lambda _org: held, emit=AsyncMock())
    worker = worker_for(service)
    await worker.start()
    yield held
    held.release.set()
    await worker.stop()


async def test_a_repeat_while_the_first_is_carried_out_gets_the_same_result(
    phone: Phone,
) -> None:
    owner = await sync_to_async(present)()
    first = phone.send()
    await poll_until(phone.requests)
    row = await sync_to_async(claim)(owner)
    # The phone changed networks; its second request reaches another process.
    second = phone.send()
    await asyncio.sleep(0.05)
    assert not first.done()
    assert not second.done()
    message = await HarnessMessage.objects.acreate(
        session=phone.session, role="assistant"
    )
    await sync_to_async(Commands.complete)(
        row.id, owner, {"ok": True, "value": str(message.id)}
    )
    answers = await asyncio.wait_for(asyncio.gather(first, second), 3)
    third = await asyncio.wait_for(phone.send(), 3)
    assert {answer.id for answer in (*answers, third)} == {message.id}
    assert await phone.requests() == 1


async def test_a_message_whose_sender_vanished_runs_once(
    phone: Phone, provider: HeldProvider
) -> None:
    lost = phone.send()
    await poll_until(phone.requests)
    lost.cancel()
    answer = await asyncio.wait_for(phone.send(), 5)
    await asyncio.wait_for(provider.entered.wait(), 3)
    # Repeats answer during the run and after it alike.
    assert (await asyncio.wait_for(phone.send(), 3)).id == answer.id
    provider.release.set()
    await poll_until(_idle(phone.session))
    assert (await asyncio.wait_for(phone.send(), 3)).id == answer.id
    assert await phone.prompts() == ["hello"]
    assert await phone.requests() == 1


def _idle(session: HarnessSession) -> Any:
    async def is_idle() -> bool:
        await session.arefresh_from_db()
        return session.status == "idle"

    return is_idle


async def test_a_repeated_steer_queues_one_message(
    phone: Phone, provider: HeldProvider
) -> None:
    await asyncio.wait_for(phone.send(), 5)
    await asyncio.wait_for(provider.entered.wait(), 3)
    api = _api(uuid.uuid4())
    first, repeat = await asyncio.wait_for(
        asyncio.gather(*(api.steer_run(phone.session, "also this") for _ in range(2))),
        3,
    )
    assert first == repeat
    pending = await sync_to_async(api.list_pending_steers)(phone.session.id)
    assert [entry.id for entry in pending] == [first.id]


async def test_a_repeated_edit_reruns_the_chat_once(
    phone: Phone, provider: HeldProvider, harness_workspace: Any
) -> None:
    provider.release.set()
    await asyncio.wait_for(phone.send(), 5)
    await poll_until(_idle(phone.session))
    prompt = await HarnessMessage.objects.aget(session=phone.session, role="user")
    api = _api(uuid.uuid4())
    options = EditOptions(
        organization_id=phone.session.organization_id,
        user_id=harness_workspace.created_by_id,
    )

    async def edit() -> HarnessMessage:
        return await asyncio.wait_for(
            api.edit_user_message(
                phone.session.id, message_id=prompt.id, prompt="bye", options=options
            ),
            5,
        )

    answer = await edit()
    await poll_until(_idle(phone.session))
    calls = len(provider.calls)
    # The message the edit replaced is gone; the repeat does not look for it.
    assert (await edit()).id == answer.id
    assert await phone.prompts() == ["bye"]
    assert len(provider.calls) == calls


async def test_a_message_refused_as_steer_is_sent_as_prompt_with_the_same_id(
    phone: Phone, provider: HeldProvider
) -> None:
    api = _api(phone.message_id)
    with pytest.raises(ConflictError) as refused:
        await asyncio.wait_for(api.steer_run(phone.session, "hello"), 3)
    assert refused.value.code == "no_active_run"
    assert not await sync_to_async(api.is_message_taken)(phone.session.id)
    answer = await asyncio.wait_for(phone.send(), 5)
    assert await sync_to_async(api.is_message_taken)(phone.session.id)
    # The answer got lost; the client asks the running chat to take the message.
    with pytest.raises(ConflictError) as taken:
        await asyncio.wait_for(api.steer_run(phone.session, "hello"), 3)
    assert taken.value.code == "message_already_sent"
    assert (await asyncio.wait_for(phone.send(), 3)).id == answer.id
    assert await phone.prompts() == ["hello"]


async def test_repeats_without_a_worker_all_fail_and_leave_nothing_behind(
    phone: Phone,
) -> None:
    results = await asyncio.wait_for(
        asyncio.gather(*(phone.send() for _ in range(3)), return_exceptions=True), 5
    )
    assert [type(result) for result in results] == [ServiceUnavailableError] * 3
    assert {getattr(result, "code", "") for result in results} == {
        "execution_unavailable"
    }
    assert await phone.requests() == 0

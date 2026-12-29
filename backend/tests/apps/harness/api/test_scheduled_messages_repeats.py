"""Clients repeat a "send later" whose answer they never got; it is sent once."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.api import common as harness_api
from apps.harness.api import scheduled_messages as scheduled_messages_api
from apps.harness.api import sessions as sessions_api
from apps.harness.contracts.commands import CommandResult, failure
from apps.harness.json_types import JsonObject
from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.scheduled_messages.service import ScheduledMessageService
from tests.apps.harness.api.phone_fixtures import Phone
from tests.apps.harness.execution.commands_fixtures import claim, present
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db(transaction=True)
served = served_by(scheduled_messages_api, sessions_api)


@pytest.fixture(autouse=True)
def quiet_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        harness_api,
        "scheduled_message_service",
        lambda: ScheduledMessageService(emit=AsyncMock()),
    )


class Later:
    """One message the client sends later, as often as it likes."""

    def __init__(self, phone: Phone, chat: uuid.UUID) -> None:
        self.phone = phone
        self.chat = chat
        self.message_id = uuid.uuid4()
        self.at = timezone.now() + timedelta(hours=1)

    @property
    def path(self) -> str:
        return f"harness/sessions/{self.chat}/scheduled-messages"

    async def schedule(self, at: datetime | None = None, **options: Any) -> Any:
        return await self.phone.post(
            self.path,
            prompt="later",
            send_at=(at or self.at).isoformat(),
            client_message_id=str(self.message_id),
            **options,
        )

    async def steered(self, outcome: CommandResult | None) -> None:
        """Let the client have sent the message into a turn, with this outcome."""
        await self.phone.worker.stop()
        payload: JsonObject = {"session_id": str(self.chat), "prompt": "later"}
        steer = await sync_to_async(Commands.enqueue_message)(
            "steer", payload, self.chat, self.message_id
        )
        if outcome is not None:
            worker = await sync_to_async(present)()
            await sync_to_async(claim)(worker)
            await sync_to_async(Commands.complete)(steer.id, worker, outcome)

    async def refused(self) -> None:
        answer = await self.schedule()
        assert (answer.status_code, answer.json()["code"]) == (
            409,
            "message_already_sent",
        )
        assert not await HarnessScheduledMessage.objects.aexists()


@pytest.fixture
async def later(phone: Phone) -> Later:
    return Later(phone, await phone.chat())


async def test_a_repeated_request_schedules_one_message(later: Later) -> None:
    at_once = await asyncio.gather(*(later.schedule() for _ in range(3)))
    assert [answer.status_code for answer in at_once] == [201] * 3
    late = await later.schedule()
    assert {answer.json()["id"] for answer in (*at_once, late)} == {late.json()["id"]}
    assert late.json()["client_message_ids"] == [str(later.message_id)]
    assert await HarnessScheduledMessage.objects.acount() == 1


async def test_a_repeat_with_another_time_moves_the_message(later: Later) -> None:
    first = (await later.schedule()).json()
    moved = await later.schedule(later.at + timedelta(hours=2))
    assert moved.status_code == 201
    assert moved.json()["id"] == first["id"]
    assert moved.json()["send_at"] > first["send_at"]
    past = await later.schedule(later.at - timedelta(days=2))
    assert past.status_code == 400
    assert await HarnessScheduledMessage.objects.acount() == 1


@pytest.mark.parametrize("delay", [timedelta(), timedelta(hours=2)])
async def test_a_repeat_sends_with_what_was_chosen_since(
    later: Later, delay: timedelta
) -> None:
    skill = str(uuid.uuid4())
    await later.schedule(mode="plan", model="first", reasoning_effort="low")
    again = await later.schedule(
        later.at + delay, model="second", reasoning_effort="high", skill_ids=[skill]
    )
    assert (again.status_code, again.json()["status"]) == (201, "pending")
    row = await HarnessScheduledMessage.objects.aget()
    assert (row.mode, row.model, row.reasoning_effort, row.skill_ids) == (
        "",
        "second",
        "high",
        [skill],
    )


async def test_a_repeat_leaves_a_message_on_its_way_as_it_is(later: Later) -> None:
    await later.schedule(model="first")
    status = HarnessScheduledMessage.Status
    for state in (status.SENDING, status.FAILED):
        await HarnessScheduledMessage.objects.aupdate(status=state)
        again = await later.schedule(model="second")
        assert (again.status_code, again.json()["status"]) == (201, state)
        row = await HarnessScheduledMessage.objects.aget()
        assert (row.model, row.status) == ("first", state)


async def test_a_sent_message_is_not_scheduled_again(later: Later) -> None:
    scheduled = (await later.schedule()).json()
    sent = await later.phone.post(f"{later.path}/{scheduled['id']}/send")
    assert sent.status_code == 202, sent.content
    await later.refused()
    await later.phone.end_turn(later.chat)
    await later.refused()
    assert await later.phone.prompts(later.chat) == ["hello", "later"]


async def test_a_message_no_turn_took_is_scheduled(later: Later) -> None:
    undelivered = failure("execution_failed", "Execution request failed")
    undelivered["error"]["undelivered"] = True
    await later.steered(undelivered)
    assert (await later.schedule()).status_code == 201


@pytest.mark.parametrize(
    ("outcome", "status", "code"),
    [
        # Clients give the text back and forget the id of the message.
        (failure("execution_interrupted", "died"), 409, "execution_interrupted"),
        (failure("execution_failed", "boom"), 409, "execution_interrupted"),
        # They give it back and keep the id: this one may still arrive.
        (None, 503, "message_sending"),
        # They forget the text as well.
        ({"ok": True, "value": "steer"}, 409, "message_already_sent"),
    ],
)
async def test_only_a_message_that_arrived_counts_as_sent(
    later: Later, outcome: CommandResult | None, status: int, code: str
) -> None:
    await later.steered(outcome)
    answer = await later.schedule()
    assert (answer.status_code, answer.json()["code"]) == (status, code)
    assert not await HarnessScheduledMessage.objects.aexists()


async def test_a_withdrawn_message_is_not_scheduled_again(later: Later) -> None:
    scheduled = (await later.schedule()).json()
    path = f"{later.path}/{scheduled['id']}"
    withdrawn = await later.phone.request("DELETE", path)
    assert (withdrawn.status_code, withdrawn.json()["content"]) == (200, "later")
    await later.refused()
    # The same words as a new message are a new message.
    later.message_id = uuid.uuid4()
    assert (await later.schedule()).status_code == 201


async def test_clients_that_send_no_id_schedule_each_time(later: Later) -> None:
    body = {"prompt": "later", "send_at": later.at.isoformat()}
    answers = [await later.phone.post(later.path, **body) for _ in range(2)]
    assert [answer.json()["client_message_ids"] for answer in answers] == [[], []]
    assert await HarnessScheduledMessage.objects.acount() == 2

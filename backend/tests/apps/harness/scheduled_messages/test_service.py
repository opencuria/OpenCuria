"""Scheduled chat messages: delivery semantics, recovery and due claims."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.contracts.commands import CommandResult, failure
from apps.harness.json_types import JsonObject
from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.scheduled_messages.service import (
    INTERRUPTED_ERROR,
    ScheduledMessageService,
)
from common.exceptions import ConflictError
from tests.apps.harness.execution.commands_fixtures import claim, present
from tests.apps.harness.scheduled_messages.schedule_fixtures import (
    FakeDelivery,
    scheduling_setup,
)

pytestmark = pytest.mark.django_db(transaction=True)

DONE: CommandResult = {"ok": True, "value": "reply"}


@pytest.fixture
def setup(db):
    return scheduling_setup()


class FakeSettings:
    """Records run options applied before a new turn."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def _record(self, name: str, session_id: uuid.UUID, value: str) -> HarnessSession:
        self.calls.append((name, value))
        return HarnessSession.objects.get(pk=session_id)

    def set_mode(self, session_id: uuid.UUID, mode: str) -> HarnessSession:
        return self._record("mode", session_id, mode)

    def set_model(self, session_id: uuid.UUID, model: str) -> HarnessSession:
        return self._record("model", session_id, model)

    def set_reasoning_effort(
        self, session_id: uuid.UUID, reasoning_effort: str
    ) -> HarnessSession:
        return self._record("effort", session_id, reasoning_effort)


def _row(setup, **fields: Any) -> HarnessScheduledMessage:
    return HarnessScheduledMessage.objects.create(
        session=setup.session,
        created_by=setup.owner,
        prompt=fields.pop("prompt", "Ship it"),
        send_at=fields.pop("send_at", timezone.now() + timedelta(hours=1)),
        **fields,
    )


async def test_delivery_applies_run_options_before_a_new_turn(setup):
    """An idle chat receives the message with its mode, model, effort and skills."""
    skill = str(uuid.uuid4())
    settings = FakeSettings()
    service = ScheduledMessageService(session_settings=settings)
    row = _row(
        setup, mode="plan", model="m-1", reasoning_effort="high", skill_ids=[skill]
    )
    delivery = FakeDelivery()

    await service.deliver(row, harness=delivery)

    assert settings.calls == [("mode", "plan"), ("model", "m-1"), ("effort", "high")]
    [(session, prompt, options)] = delivery.starts
    assert session.id == setup.session.id
    assert prompt == "Ship it"
    assert options.skill_ids == [skill]
    assert options.organization_id == setup.org.id


async def test_delivery_switches_path_when_the_run_state_changes(setup):
    """A run that just ended gets a new turn; a run that just started is steered."""
    service = ScheduledMessageService(session_settings=FakeSettings())
    ended = FakeDelivery(
        running=True,
        steer_error=ConflictError("ended", code="no_active_run"),
    )
    await service.deliver(_row(setup), harness=ended)
    assert ended.steers == []
    assert len(ended.starts) == 1

    class StartsMeanwhile(FakeDelivery):
        async def start_run(self, session, prompt, options):
            self.running = True
            raise ConflictError("already has an active run")

    started = StartsMeanwhile()
    skill = str(uuid.uuid4())
    await service.deliver(_row(setup, skill_ids=[skill]), harness=started)
    assert started.steers == [("Ship it", setup.owner.id)]
    assert started.steered_skills == [[skill]]

    refused = FakeDelivery(start_error=ConflictError("Workspace is stopping"))
    with pytest.raises(ConflictError, match="stopping"):
        await service.deliver(_row(setup), harness=refused)


async def test_stale_deliveries_fail_and_due_messages_are_claimed_once(setup):
    """Lost deliveries become retryable; a due message is fenced exactly once."""
    published: list[dict[str, Any]] = []

    async def emit(event: str, data: dict[str, Any], workspace_id: str) -> None:
        published.append(data)

    service = ScheduledMessageService(emit=emit)
    now = timezone.now()
    stale = _row(
        setup,
        status=HarnessScheduledMessage.Status.SENDING,
        claimed_at=now - timedelta(hours=1),
    )
    due = _row(setup, send_at=now - timedelta(seconds=1))
    later = _row(setup, send_at=now + timedelta(minutes=5))

    assert await service.recover_stale(now=now) == 1
    stale.refresh_from_db()
    assert stale.status == HarnessScheduledMessage.Status.FAILED
    assert stale.error == INTERRUPTED_ERROR
    assert published
    assert published[-1]["session_id"] == str(setup.session.id)

    assert [row.id for row in service.claim_due(now)] == [due.id]
    assert service.claim_due(now) == []
    later.refresh_from_db()
    assert later.status == HarnessScheduledMessage.Status.PENDING


async def test_a_message_is_sent_under_the_id_of_its_client_or_its_own(setup):
    """The chat then shows by the id that the message arrived."""
    service = ScheduledMessageService(session_settings=FakeSettings())
    chosen = uuid.uuid4()
    unnamed = _row(setup)
    delivery = FakeDelivery()
    await service.deliver(_row(setup, client_message_id=chosen), harness=delivery)
    await service.deliver(unnamed, harness=delivery)
    assert delivery.message_ids == [chosen, unnamed.id]


@pytest.mark.parametrize("running", [False, True])
async def test_a_delivery_interrupted_after_it_arrived_is_not_repeated(setup, running):
    already = ConflictError("sent before", code="message_already_sent")
    delivery = FakeDelivery(running=running, steer_error=already, start_error=already)
    service = ScheduledMessageService(session_settings=FakeSettings())
    await service.deliver(_row(setup), harness=delivery)
    assert (delivery.starts, delivery.steers) == ([], [])


@pytest.mark.parametrize("failed", [False, True])
async def test_only_a_failed_delivery_is_sent_anew(setup, failed):
    """Its author read the reason and pressed send again."""
    row = _row(setup)
    chat, owner = setup.session.id, await sync_to_async(present)()
    payload: JsonObject = {"session_id": str(chat), "prompt": "Ship it"}
    earlier = await sync_to_async(Commands.enqueue_message)(
        "start", payload, chat, row.id
    )
    await sync_to_async(claim)(owner)
    # The chat got a message of another turn meanwhile, so only the reason tells.
    await HarnessMessage.objects.acreate(session=setup.session, role="user")
    outcome = failure("execution_failed", "No provider") if failed else DONE
    await sync_to_async(Commands.complete)(earlier.id, owner, outcome)
    service = ScheduledMessageService(session_settings=FakeSettings())
    await service.deliver(row, harness=FakeDelivery())
    assert await sync_to_async(Commands.is_message_taken)(chat, row.id) is not failed

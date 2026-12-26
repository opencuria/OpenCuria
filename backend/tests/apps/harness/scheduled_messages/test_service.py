"""Scheduled chat messages: delivery semantics, recovery and due claims."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.harness.models.sessions import HarnessSession
from apps.harness.scheduled_messages.service import (
    INTERRUPTED_ERROR,
    ScheduledMessageService,
)
from common.exceptions import ConflictError
from tests.apps.harness.scheduled_messages.schedule_fixtures import (
    FakeDelivery,
    scheduling_setup,
)

pytestmark = pytest.mark.django_db(transaction=True)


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

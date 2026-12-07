"""Durable harness commands: a valid claim state machine and secret-free labels."""

from __future__ import annotations

import uuid

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.harness.models.commands import (
    HarnessCommand,
    HarnessExecutionHeartbeat,
    HarnessSteeringSnapshot,
)
from apps.harness.models.sessions import HarnessSession

pytestmark = pytest.mark.django_db


def test_commands_move_from_queued_to_claimed_to_completed():
    command = HarnessCommand.objects.create(kind="run", payload_encrypted="gAAAA")
    assert (command.state, str(command)) == ("queued", "HarnessCommand(run, queued)")
    command.state, command.owner_id, command.claimed_at = (
        "claimed",
        uuid.uuid4(),
        timezone.now(),
    )
    command.save()
    command.state, command.completed_at = "completed", timezone.now()
    command.save()
    assert "gAAAA" not in str(command)


@pytest.mark.parametrize(
    "fields",
    [
        {"state": "queued", "owner_id": uuid.uuid4()},
        {"state": "claimed"},
        {"state": "claimed", "owner_id": uuid.uuid4()},
        {"state": "completed", "owner_id": uuid.uuid4(), "claimed_at": timezone.now()},
    ],
)
def test_inconsistent_claim_states_are_refused(fields):
    with transaction.atomic(), pytest.raises(IntegrityError):
        HarnessCommand.objects.create(kind="run", payload_encrypted="x", **fields)


def test_heartbeats_and_steering_snapshots_name_their_owner(
    harness_session: HarnessSession,
):
    owner = uuid.uuid4()
    beat = HarnessExecutionHeartbeat.objects.create(
        owner_id=owner, beat_at=timezone.now()
    )
    assert str(beat).startswith(f"HarnessExecutionHeartbeat({owner}, ")
    snapshot = HarnessSteeringSnapshot.objects.create(session=harness_session)
    assert str(snapshot) == f"HarnessSteeringSnapshot({harness_session.id})"
    harness_session.delete()
    assert not HarnessSteeringSnapshot.objects.exists()

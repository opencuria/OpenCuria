"""Tests for durable execution command, presence and steering storage."""

from __future__ import annotations

import uuid

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.harness.contracts.commands import CommandResult
from apps.harness.models.commands import (
    HarnessCommand,
    HarnessExecutionHeartbeat,
    HarnessSteeringSnapshot,
)
from apps.harness.repositories.commands import (
    ExecutionHeartbeatRepository as Heartbeats,
)
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.repositories.commands import SteeringSnapshotRepository
from tests.apps.harness.execution.commands_fixtures import (
    claim,
    expire_presence,
    failure_code,
)


@pytest.mark.django_db(transaction=True)
def test_command_identity_ownership_and_encryption_are_persistent():
    row = Commands.enqueue("start", {"prompt": "sensitive prompt"})
    assert "sensitive prompt" not in row.payload_encrypted
    assert Commands.decode_payload(row)["prompt"] == "sensitive prompt"
    first_owner, other_owner = uuid.uuid4(), uuid.uuid4()
    claimed = claim(first_owner)
    assert claimed.id == row.id
    assert claimed.state == HarnessCommand.State.CLAIMED
    assert Commands.claim(other_owner) is None
    assert not Commands.complete(row.id, other_owner, {"ok": True, "value": None})
    assert Commands.complete(
        row.id, first_owner, {"ok": True, "value": "private result"}
    )
    result = Commands.get(row.id)
    assert result.payload_encrypted == ""
    assert "private result" not in result.result_encrypted
    assert Commands.decode_result(result) == {"ok": True, "value": "private result"}
    late: CommandResult = {
        "ok": False,
        "error": {"type": "ConflictError", "code": "late", "message": "late"},
    }
    assert not Commands.complete(row.id, first_owner, late)
    with transaction.atomic(), pytest.raises(IntegrityError):
        HarnessCommand.objects.create(
            kind="start", state="claimed", payload_encrypted=""
        )


@pytest.mark.django_db(transaction=True)
def test_crashed_claims_are_settled_without_replaying_effects():
    claimed = Commands.enqueue("start", {"prompt": "one"})
    owner = uuid.uuid4()
    Commands.claim(owner)
    queued = Commands.enqueue("abort", {"session_id": str(uuid.uuid4())})
    assert Commands.interrupt_claimed() == 1
    assert Commands.interrupt_claimed() == 0
    assert failure_code(Commands.get(claimed.id)) == "execution_interrupted"
    assert claim(uuid.uuid4()).id == queued.id


@pytest.mark.django_db(transaction=True)
def test_presence_is_fresh_per_owner_until_it_expires_or_is_removed():
    owner, other = uuid.uuid4(), uuid.uuid4()
    assert not Heartbeats.is_alive()
    Heartbeats.beat(owner)
    assert Heartbeats.is_alive()
    assert Heartbeats.is_alive(owner)
    assert not Heartbeats.is_alive(other)
    expire_presence(owner)
    assert not Heartbeats.is_alive()
    Heartbeats.beat(other)
    assert Heartbeats.prune() == 1
    assert list(
        HarnessExecutionHeartbeat.objects.values_list("owner_id", flat=True)
    ) == [other]
    Heartbeats.remove(other)
    assert not Heartbeats.is_alive()


@pytest.mark.django_db(transaction=True)
def test_only_unclaimed_requests_can_be_withdrawn():
    claimed = Commands.enqueue("abort", {"session_id": str(uuid.uuid4())})
    owner = uuid.uuid4()
    assert claim(owner).id == claimed.id
    queued = Commands.enqueue("abort", {"session_id": str(uuid.uuid4())})
    assert not Commands.withdraw(claimed.id)
    assert Commands.get(claimed.id).state == HarnessCommand.State.CLAIMED
    assert Commands.withdraw(queued.id)
    assert not HarnessCommand.objects.filter(pk=queued.id).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["abort", "delete"])
def test_prioritized_control_fences_only_earlier_queued_admissions(kind):
    session_id, other_session = uuid.uuid4(), uuid.uuid4()
    running = Commands.enqueue("start", {"session_id": str(session_id)})
    owner = uuid.uuid4()
    assert claim(owner).id == running.id
    earlier = [
        Commands.enqueue(name, {"session_id": str(session_id)})
        for name in ("start", "edit")
    ]
    unrelated = Commands.enqueue("start", {"session_id": str(other_session)})
    control = Commands.enqueue(kind, {"session_id": str(session_id)})
    later = Commands.enqueue("start", {"session_id": str(session_id)})
    assert claim(owner, allowed_kinds={kind}).id == control.id
    for row in earlier:
        result = Commands.get(row.id)
        assert result.state == "completed"
        assert failure_code(result) == "execution_superseded"
    assert Commands.get(running.id).state == "claimed"
    assert Commands.get(unrelated.id).state == "queued"
    assert Commands.get(later.id).state == "queued"
    assert Commands.claim(owner, allowed_kinds=set()) is None
    assert claim(owner, allowed_kinds={"start", "edit"}).id == unrelated.id


@pytest.mark.django_db(transaction=True)
def test_later_start_waits_for_stop_without_blocking_other_sessions():
    session_id = uuid.uuid4()
    control = Commands.enqueue("abort", {"session_id": str(session_id)})
    later = Commands.enqueue("start", {"session_id": str(session_id)})
    unrelated = Commands.enqueue("start", {"session_id": str(uuid.uuid4())})
    owner = uuid.uuid4()
    assert claim(owner, allowed_kinds={"start"}).id == unrelated.id
    assert Commands.claim(owner, allowed_kinds={"start"}) is None
    assert claim(owner, allowed_kinds={"abort"}).id == control.id
    assert Commands.claim(owner, allowed_kinds={"start"}) is None
    Commands.complete(control.id, owner, {"ok": True, "value": None})
    assert claim(owner, allowed_kinds={"start"}).id == later.id


@pytest.mark.django_db
def test_unknown_kinds_and_mismatched_sessions_are_refused() -> None:
    with pytest.raises(ValueError, match="Unknown harness command"):
        Commands.enqueue("reboot", {})
    session = uuid.uuid4()
    with pytest.raises(ValueError, match="does not match payload"):
        Commands.enqueue("start", {"session_id": str(uuid.uuid4())}, session)
    row = Commands.enqueue("start", {"session_id": str(session)}, session)
    assert row.session_id == session
    implied = Commands.enqueue("abort", {"session_id": str(session)})
    assert Commands.get(implied.id).session_id == session
    assert not HarnessCommand.objects.filter(kind="reboot").exists()


@pytest.mark.django_db
def test_claims_respect_the_allowed_lanes_and_creation_order() -> None:
    first = Commands.enqueue("steer", {"session_id": str(uuid.uuid4())})
    start = Commands.enqueue("start", {"prompt": "x"})
    owner = uuid.uuid4()
    assert claim(owner, allowed_kinds={"start"}).id == start.id
    assert claim(owner).id == first.id
    assert Commands.claim(owner) is None


@pytest.mark.django_db
def test_steering_snapshots_are_encrypted_per_session() -> None:
    session, other = uuid.uuid4(), uuid.uuid4()
    assert SteeringSnapshotRepository.get(session) == []
    entries = [{"id": "s1", "content": "secret steer"}]
    SteeringSnapshotRepository.set(session, entries)
    SteeringSnapshotRepository.set(session, [*entries, {"id": "s2", "content": "b"}])
    stored = HarnessSteeringSnapshot.objects.get(session_id=session)
    assert "secret steer" not in stored.payload_encrypted
    assert [e["id"] for e in SteeringSnapshotRepository.get(session)] == ["s1", "s2"]
    assert SteeringSnapshotRepository.get(other) == []
    SteeringSnapshotRepository.clear()
    assert SteeringSnapshotRepository.get(session) == []


@pytest.mark.django_db
def test_the_oldest_allowed_command_is_claimed_first() -> None:
    older = Commands.enqueue("steer", {"session_id": str(uuid.uuid4())})
    newer = Commands.enqueue("steer", {"session_id": str(uuid.uuid4())})
    owner = uuid.uuid4()
    assert claim(owner).id == older.id
    assert claim(owner).id == newer.id


@pytest.mark.django_db
def test_a_stop_fences_same_instant_starts_by_id_only() -> None:
    """Ties on the creation time are ordered by id, like the claim itself."""
    session = uuid.uuid4()
    control = Commands.enqueue("abort", {"session_id": str(session)})
    before = after = None
    while before is None or after is None:
        row = Commands.enqueue("start", {"session_id": str(session)})
        HarnessCommand.objects.filter(pk=row.pk).update(created_at=control.created_at)
        if row.id < control.id and before is None:
            before = row
        elif row.id > control.id and after is None:
            after = row
        else:
            row.delete()
    assert claim(uuid.uuid4(), allowed_kinds={"abort"}).id == control.id
    assert Commands.get(before.id).state == "completed"
    assert Commands.get(after.id).state == "queued"


def _transactions(queries: CaptureQueriesContext) -> int:
    return sum(query["sql"].startswith("BEGIN") for query in queries.captured_queries)


@pytest.mark.django_db(transaction=True)
def test_looking_for_work_takes_no_write_lock() -> None:
    """An idle worker looks all the time; SQLite has one writer for everybody."""
    done = Commands.enqueue("abort", {})
    owner = uuid.uuid4()
    claim(owner)
    Commands.complete(done.id, owner, {"ok": True, "value": None})

    with CaptureQueriesContext(connection) as queries:
        assert Commands.claim(owner) is None

    assert len(queries) == 1
    assert _transactions(queries) == 0


@pytest.mark.django_db(transaction=True)
def test_a_renewed_presence_is_one_statement() -> None:
    """The heartbeat creates its row once and only updates it from then on."""
    owner = uuid.uuid4()
    Heartbeats.beat(owner)
    first = HarnessExecutionHeartbeat.objects.get(owner_id=owner).beat_at

    with CaptureQueriesContext(connection) as queries:
        Heartbeats.beat(owner)

    assert len(queries) == 1
    assert HarnessExecutionHeartbeat.objects.get(owner_id=owner).beat_at > first

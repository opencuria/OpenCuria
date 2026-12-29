"""Tests for durable execution commands, who may claim them, and steering storage."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.harness.contracts.commands import CommandResult
from apps.harness.contracts.workers import WorkerIdentity
from apps.harness.models.commands import HarnessCommand, HarnessSteeringSnapshot
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.repositories.commands import (
    COMPLETED_KEPT_FOR,
    SteeringSnapshotRepository,
)
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.repositories.execution_workers import (
    ExecutionWorkerRepository as Workers,
)
from tests.apps.harness.execution.commands_fixtures import (
    claim,
    expire_presence,
    failure_code,
    move,
    present,
    running,
)
from tests.apps.harness.support.helpers import create_session


@pytest.mark.django_db(transaction=True)
def test_command_identity_ownership_and_encryption_are_persistent():
    row = Commands.enqueue("start", {"prompt": "sensitive prompt"})
    assert "sensitive prompt" not in row.payload_encrypted
    assert Commands.decode_payload(row)["prompt"] == "sensitive prompt"
    first_owner, other_owner = present(), present()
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
    owner = present()
    Commands.claim(owner)
    queued = Commands.enqueue("abort", {"session_id": str(uuid.uuid4())})
    assert Commands.interrupt_claimed() == 0
    Workers.leave(owner)
    assert Commands.interrupt_claimed() == 1
    assert Commands.interrupt_claimed() == 0
    assert failure_code(Commands.get(claimed.id)) == "execution_interrupted"
    assert claim(present()).id == queued.id


@pytest.mark.django_db(transaction=True)
def test_only_unclaimed_requests_can_be_withdrawn():
    claimed = Commands.enqueue("abort", {"session_id": str(uuid.uuid4())})
    owner = present()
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
    owner = present()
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
    owner = present()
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
    owner = present()
    assert claim(owner, allowed_kinds={"start"}).id == start.id
    assert claim(owner).id == first.id
    assert Commands.claim(owner) is None


@pytest.mark.django_db
def test_steering_snapshots_are_encrypted_and_live_as_long_as_a_run(
    harness_session,
) -> None:
    session, other = harness_session.id, uuid.uuid4()
    assert SteeringSnapshotRepository.get(session) == []
    entries = [{"id": "s1", "content": "secret steer"}]
    SteeringSnapshotRepository.set(session, entries)
    SteeringSnapshotRepository.set(session, [*entries, {"id": "s2", "content": "b"}])
    stored = HarnessSteeringSnapshot.objects.get(session_id=session)
    assert "secret steer" not in stored.payload_encrypted
    assert [e["id"] for e in SteeringSnapshotRepository.get(session)] == ["s1", "s2"]
    assert SteeringSnapshotRepository.get(other) == []
    run = running(harness_session, present())
    SteeringSnapshotRepository.clear_unowned()
    assert SteeringSnapshotRepository.get(session)
    HarnessRun.objects.filter(id=run.id).update(status="interrupted")
    SteeringSnapshotRepository.clear_unowned()
    assert SteeringSnapshotRepository.get(session) == []


@pytest.mark.django_db
def test_the_oldest_allowed_command_is_claimed_first() -> None:
    older = Commands.enqueue("steer", {"session_id": str(uuid.uuid4())})
    newer = Commands.enqueue("steer", {"session_id": str(uuid.uuid4())})
    owner = present()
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
    assert claim(present(), allowed_kinds={"abort"}).id == control.id
    assert Commands.get(before.id).state == "completed"
    assert Commands.get(after.id).state == "queued"


def _transactions(queries: CaptureQueriesContext) -> int:
    return sum(query["sql"].startswith("BEGIN") for query in queries.captured_queries)


@pytest.mark.django_db(transaction=True)
def test_looking_for_work_takes_no_write_lock() -> None:
    """An idle worker looks all the time: one query, no transaction."""
    done = Commands.enqueue("abort", {})
    owner = present()
    claim(owner)
    Commands.complete(done.id, owner, {"ok": True, "value": None})

    with CaptureQueriesContext(connection) as queries:
        assert Commands.claim(owner) is None

    assert len(queries) == 1
    assert _transactions(queries) == 0


def _stop(session_id: uuid.UUID) -> HarnessCommand:
    return Commands.enqueue("abort", {"session_id": str(session_id)})


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("fields", "start", "stop"),
    [
        ({}, True, True),
        ({"state": "draining"}, False, False),
        ({"state": "standby"}, False, False),
        ({"paused_until": timezone.now() + timedelta(hours=1)}, False, True),
        ({"paused_until": timezone.now() - timedelta(seconds=1)}, True, True),
    ],
)
def test_only_an_active_worker_that_is_not_paused_admits(fields, start, stop) -> None:
    owner = present(**fields)
    Commands.enqueue("start", {"prompt": "x"})
    _stop(uuid.uuid4())
    assert (Commands.claim(owner, allowed_kinds={"start"}) is not None) is start
    assert (Commands.claim(owner, allowed_kinds={"abort"}) is not None) is stop


@pytest.mark.django_db(transaction=True)
def test_a_worker_nobody_knows_any_more_claims_nothing() -> None:
    """It was declared dead: what it would start is recovered already."""
    Commands.enqueue("start", {"prompt": "x"})
    assert Commands.claim(uuid.uuid4()) is None


@pytest.mark.django_db(transaction=True)
def test_a_control_goes_to_the_worker_that_has_the_sessions_run(
    harness_workspace,
) -> None:
    """Whatever subagent it names, and however long the run is being replaced."""
    active, draining = present(), present(state="draining")
    root = create_session(harness_workspace)
    child = create_session(harness_workspace, parent_id=root.id)
    grandchild = create_session(harness_workspace, parent_id=child.id)
    idle = create_session(harness_workspace)
    run = running(root, draining)
    for session in (grandchild, root):
        command = _stop(session.id)
        assert Commands.claim(active) is None
        assert Commands.belongs_to(command, draining)
        assert not Commands.belongs_to(command, active)
        assert claim(draining).id == command.id
        assert Commands.complete(command.id, draining, {"ok": True, "value": None})
    # Without a run the active worker answers, also while others drain.
    command = _stop(idle.id)
    assert Commands.claim(draining) is None
    assert claim(active).id == command.id
    # The nearest run decides: a subagent may have moved on its own.
    nested = running(child, active)
    command = _stop(grandchild.id)
    assert Commands.claim(draining) is None
    assert claim(active).id == command.id
    for row in (run, nested):
        HarnessRun.objects.filter(id=row.id).update(status="completed")
    assert Commands.belongs_to(command, active)


@pytest.mark.django_db(transaction=True)
def test_a_control_waits_for_the_worker_that_is_admitting_the_run(
    harness_workspace,
) -> None:
    """The run has no row yet, but the claimed start says who creates it."""
    session = create_session(harness_workspace)
    old = present(release="old")
    start = Commands.enqueue("start", {"session_id": str(session.id)})
    assert claim(old).id == start.id
    new = uuid.uuid4()
    Workers.join(WorkerIdentity(new, release="new"))
    stop = _stop(session.id)
    assert Commands.claim(new) is None
    assert claim(old).id == stop.id


@pytest.mark.django_db(transaction=True)
def test_a_request_put_back_goes_to_the_runs_new_owner(harness_workspace) -> None:
    active, draining = present(), present(state="draining")
    run = running(create_session(harness_workspace), draining)
    stop = _stop(run.session_id)
    assert claim(draining).id == stop.id
    move(run, active)
    assert not Commands.belongs_to(stop, draining)
    assert not Commands.put_back(stop.id, active)
    assert Commands.put_back(stop.id, draining)
    assert not Commands.put_back(stop.id, draining)
    assert Commands.claim(draining) is None
    assert claim(active).id == stop.id
    # An answered one stays answered.
    assert Commands.complete(stop.id, active, {"ok": True, "value": None})
    assert not Commands.put_back(stop.id, active)


@pytest.mark.django_db(transaction=True)
def test_a_queued_request_is_served_only_by_a_living_worker(harness_workspace) -> None:
    draining = present(state="draining")
    run = running(create_session(harness_workspace), draining)
    start = Commands.enqueue("start", {"session_id": str(run.session_id)})
    stop = _stop(run.session_id)
    elsewhere = _stop(uuid.uuid4())
    assert not Commands.can_be_served(start)
    assert Commands.can_be_served(stop)
    assert not Commands.can_be_served(elsewhere)
    expire_presence(draining)
    assert not Commands.can_be_served(stop)
    present()
    assert all(map(Commands.can_be_served, (start, stop, elsewhere)))


def _settled(
    *, age: timedelta, client_message_id: uuid.UUID | None = None
) -> uuid.UUID:
    """Store a request of this *age* that was completed at once."""
    asked = timezone.now() - age
    row = HarnessCommand.objects.create(
        kind="start",
        session_id=uuid.uuid4(),
        state="completed",
        owner_id=uuid.uuid4(),
        claimed_at=asked,
        completed_at=asked,
        client_message_id=client_message_id,
    )
    HarnessCommand.objects.filter(pk=row.pk).update(created_at=asked)
    return row.pk


@pytest.mark.django_db(transaction=True)
def test_requests_completed_long_ago_are_forgotten_oldest_first(monkeypatch):
    monkeypatch.setattr("apps.harness.repositories.commands._FORGOTTEN_AT_ONCE", 2)
    old = COMPLETED_KEPT_FOR + timedelta(minutes=1)
    gone = [
        _settled(age=old),
        _settled(age=old + timedelta(days=2)),
        _settled(age=old + timedelta(days=1), client_message_id=uuid.uuid4()),
    ]
    kept = {
        _settled(age=COMPLETED_KEPT_FOR - timedelta(minutes=1)),
        # A client may still repeat this message.
        _settled(age=timedelta(hours=1), client_message_id=uuid.uuid4()),
    }
    # Nobody carried these out yet, however old they are.
    owner = present()
    for waiting in ("claimed", "queued"):
        row = Commands.enqueue("abort", {"session_id": str(uuid.uuid4())})
        if waiting == "claimed":
            assert claim(owner).id == row.id
        HarnessCommand.objects.filter(pk=row.pk).update(
            created_at=timezone.now() - old - timedelta(days=9)
        )
        kept.add(row.pk)

    assert Commands.forget_completed() == 2
    assert set(HarnessCommand.objects.values_list("pk", flat=True)) == {gone[0], *kept}
    assert Commands.forget_completed() == 1
    assert Commands.forget_completed() == 0
    assert set(HarnessCommand.objects.values_list("pk", flat=True)) == kept

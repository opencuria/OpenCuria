"""Which execution worker is active, who replaced whom, and who is gone."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.harness.contracts.workers import NoSuchWorkerError, WorkerIdentity
from apps.harness.models.commands import HarnessExecutionHeartbeat
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.repositories.execution_workers import (
    ExecutionWorkerRepository as Workers,
)
from tests.apps.harness.execution.commands_fixtures import (
    claim,
    expire_presence,
    present,
)

pytestmark = pytest.mark.django_db(transaction=True)


def _join(release: str) -> uuid.UUID:
    owner = uuid.uuid4()
    Workers.join(WorkerIdentity(owner, release=release, version=f"v-{release}"))
    return owner


def _state(owner: uuid.UUID) -> str | None:
    row = HarnessExecutionHeartbeat.objects.filter(owner_id=owner).first()
    return row.state if row else None


def _silence(owner: uuid.UUID, seconds: float = 31) -> None:
    HarnessExecutionHeartbeat.objects.filter(owner_id=owner).update(
        beat_at=timezone.now() - timedelta(seconds=seconds)
    )


def test_a_newer_release_replaces_the_active_worker_and_never_loses_to_it() -> None:
    old = _join("r1")
    assert _state(old) == "active"
    new = _join("r2")
    assert (_state(old), _state(new)) == ("draining", "active")
    row = HarnessExecutionHeartbeat.objects.get(owner_id=old)
    assert row.draining_since is not None
    # The restarted container of the old release stands by, again and again.
    returned = [_join("r1") for _ in range(2)]
    assert [_state(owner) for owner in returned] == ["standby", "standby"]
    assert _state(new) == "active"


def test_a_restarted_worker_of_the_same_release_replaces_its_predecessor() -> None:
    first, second = _join("r1"), _join("r1")
    assert (_state(first), _state(second)) == ("draining", "active")


def test_an_explicit_activation_reverses_who_replaced_whom() -> None:
    """The installer's rollback, and the update that follows it."""
    old, new = _join("r1"), _join("r2")
    assert Workers.activate("r1").owner_id == old
    assert (_state(old), _state(new)) == ("active", "draining")
    row = HarnessExecutionHeartbeat.objects.get(owner_id=old)
    assert row.draining_since is None
    assert _state(_join("r2")) == "standby"
    assert _state(_join("r3")) == "active"
    assert _state(_join("r1")) == "standby"


@pytest.mark.parametrize("target", ["owner", "release", "version"])
def test_a_worker_is_activated_by_any_of_its_names(target) -> None:
    owner = _join("r1")
    _join("r2")
    name = {"owner": str(owner), "release": "r1", "version": "v-r1"}[target]
    assert Workers.activate(name).owner_id == owner
    assert _state(owner) == "active"


def test_only_a_living_worker_can_be_activated() -> None:
    old, new = _join("r1"), _join("r2")
    expire_presence(old)
    for target in ("r1", str(old), "unknown", ""):
        with pytest.raises(NoSuchWorkerError):
            Workers.activate(target)
    assert _state(new) == "active"
    # Of several with that release the latest one is meant.
    second = _join("r1")
    third = _join("r1")
    assert Workers.activate("r1").owner_id == third
    assert _state(second) == "standby"


def test_a_worker_of_the_previous_release_is_waited_for() -> None:
    """LEGACY(worker-without-ownership): it neither drains nor checks its runs."""
    before = uuid.uuid4()
    HarnessExecutionHeartbeat.objects.create(owner_id=before, beat_at=timezone.now())
    owner = _join("r1")
    assert (_state(before), _state(owner)) == ("active", "standby")
    with pytest.raises(NoSuchWorkerError):
        Workers.activate(str(before))
    assert not Workers.take_over(owner)
    Workers.leave(before)
    assert Workers.take_over(owner)
    # From now on it is a release like any other.
    assert _state(_join("r2")) == "active"
    assert _state(_join("r1")) == "standby"


def test_a_dead_active_worker_is_replaced_for_good() -> None:
    dead, other = _join("r2"), present(state="standby", release="r1")
    assert not Workers.take_over(other)
    _silence(dead)
    assert Workers.take_over(other)
    assert (_state(dead), _state(other)) == ("draining", "active")
    assert _state(_join("r2")) == "standby"


def test_a_worker_that_stopped_in_order_gets_its_work_back() -> None:
    old, new = _join("r1"), _join("r2")
    Workers.drain(new)
    Workers.leave(new)
    assert Workers.take_over(old)
    assert _state(_join("r2")) == "active"
    assert not Workers.take_over(uuid.uuid4())


def test_only_dead_workers_are_given_up_and_they_come_back_draining() -> None:
    dead, living = _join("r1"), _join("r2")
    _silence(dead)
    assert Workers.give_up([dead, living]) == 1
    assert (_state(dead), _state(living)) == (None, "active")
    assert not Workers.beat(WorkerIdentity(dead, release="r1"))
    assert _state(dead) == "draining"
    assert Workers.beat(WorkerIdentity(dead, release="r1"))
    assert Workers.give_up([]) == 0


def test_a_drained_worker_leaves_only_without_open_requests() -> None:
    old = _join("r1")
    assert not Workers.leave_drained(old)
    command = Commands.enqueue("start", {"prompt": "x"})
    assert claim(old).id == command.id
    _join("r2")
    assert not Workers.leave_drained(old)
    Commands.complete(command.id, old, {"ok": True, "value": None})
    assert Workers.leave_drained(old)
    assert _state(old) is None
    assert not Workers.leave_drained(old)


def test_a_pause_reaches_the_successor_and_ends() -> None:
    old = _join("r1")
    standby = present(state="standby", release="r0")
    Workers.pause(60)
    new = _join("r2")
    rows = {row.owner_id: row.paused_until for row in Workers.list_all()}
    assert rows[old] == rows[new] is not None
    assert rows[standby] is None
    Workers.resume()
    assert not any(row.paused_until for row in Workers.list_all())


def test_presence_is_fresh_per_owner_until_it_expires_or_is_removed() -> None:
    assert not Workers.is_alive()
    owner, other = _join("r1"), present(state="draining")
    assert all(map(Workers.is_alive, (None, owner, other)))
    assert not Workers.is_alive(uuid.uuid4())
    expire_presence(owner)
    assert not Workers.is_alive()
    assert not Workers.is_alive(owner)
    assert Workers.is_alive(other)
    Workers.leave(other)
    assert not Workers.is_alive(other)


def test_a_renewed_presence_is_one_statement() -> None:
    identity = WorkerIdentity(uuid.uuid4())
    Workers.join(identity)
    first = HarnessExecutionHeartbeat.objects.get(owner_id=identity.owner_id).beat_at
    with CaptureQueriesContext(connection) as queries:
        assert Workers.beat(identity)
    assert len(queries) == 1
    row = HarnessExecutionHeartbeat.objects.get(owner_id=identity.owner_id)
    assert row.beat_at > first

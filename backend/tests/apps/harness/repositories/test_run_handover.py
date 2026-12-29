"""Tests for the rows of runs between two workers."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.utils import timezone

from apps.harness.models.commands import HarnessExecutionHeartbeat
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories import run_handover
from apps.harness.repositories.run_fence import RunOwnershipLostError
from apps.harness.repositories.run_handover import (
    RUN_READY_SIGNAL,
    RunHandoverRepository,
)
from apps.harness.runs.run_tree import DepartingRun
from common.utils import decrypt_value
from tests.apps.harness.support.helpers import create_session

pytestmark = pytest.mark.django_db


class World:
    """Runs of one worker, and workers in any state."""

    def __init__(self, workspace: Any) -> None:
        self.workspace = workspace
        self.old = self.worker("draining")
        self.active = self.worker("active")
        self.signals: list[str] = []

    def worker(self, state: str) -> uuid.UUID:
        row = HarnessExecutionHeartbeat.objects.create(
            owner_id=uuid.uuid4(), beat_at=timezone.now(), state=state
        )
        return row.owner_id

    def run(self, parent: HarnessSession | None = None, **fields: Any) -> HarnessRun:
        """Return a run the old worker drives."""
        session = create_session(
            self.workspace, parent_id=None if parent is None else parent.id
        )
        answer = HarnessMessage.objects.create(
            session=session, role="assistant", position=1
        )
        return HarnessRun.objects.create(
            **{
                "session": session,
                "assistant_message": answer,
                "organization_id": session.organization_id,
                "status": "running",
                "worker_id": self.old,
                "heartbeat_at": timezone.now() - timedelta(minutes=5),
                **fields,
            }
        )

    def ready(self, parent: HarnessSession | None = None) -> HarnessRun:
        """Return a run that waits for the active worker."""
        run = self.run(parent)
        RunHandoverRepository.store_ready([_leaving(run)])
        run.refresh_from_db()
        return run


def _leaving(run: HarnessRun, text: str = "state") -> DepartingRun:
    return DepartingRun(run.id, run.owner_token, {"text": text})


@pytest.fixture
def world(harness_workspace, monkeypatch) -> World:
    world = World(harness_workspace)

    class Signals:
        notify = staticmethod(world.signals.append)

    monkeypatch.setattr(run_handover, "wake_signals", Signals)
    return world


def test_a_tree_is_given_away_in_one_step(world, django_capture_on_commit_callbacks):
    root = world.run()
    child = world.run(root.session)
    leaving = [_leaving(root, "root"), _leaving(child, "a secret")]
    with django_capture_on_commit_callbacks(execute=True):
        RunHandoverRepository.store_ready(leaving)
        assert world.signals == []
    assert world.signals == [RUN_READY_SIGNAL]
    for run, given in zip((root, child), leaving, strict=True):
        before = run.owner_token
        run.refresh_from_db()
        assert run.status == "running"
        assert run.handover_status == "ready"
        assert run.worker_id is None
        assert run.owner_token == given.ready_token != before
        assert run.heartbeat_at > timezone.now() - timedelta(minutes=1)
        assert json.loads(decrypt_value(run.handover_state_encrypted)) == given.state
    assert "secret" not in child.handover_state_encrypted


def test_a_run_waits_without_the_lease_of_its_ended_engine(world):
    """Whoever recovers it must not look for an engine that is not there."""
    run = world.run(lease_id=uuid.uuid4(), lease_epoch="epoch")
    RunHandoverRepository.store_ready([_leaving(run)])
    run.refresh_from_db()
    assert (run.lease_id, run.lease_epoch) == (None, "")


def test_giving_away_twice_is_giving_away_once(world):
    """The answer to the first attempt was lost with the connection."""
    run = world.run()
    leaving = _leaving(run)
    RunHandoverRepository.store_ready([leaving])
    first = HarnessRun.objects.values().get(id=run.id)
    RunHandoverRepository.store_ready([leaving])
    assert HarnessRun.objects.values().get(id=run.id) == first


@pytest.mark.parametrize("change", ["taken over", "ended", "deleted"])
def test_a_tree_with_a_run_that_is_not_ours_stays(world, change):
    root = world.run()
    child = world.run(root.session)
    leaving = [_leaving(root), _leaving(child)]
    row = HarnessRun.objects.filter(id=child.id)
    if change == "taken over":
        row.update(owner_token=uuid.uuid4())
    elif change == "ended":
        row.update(status="closing")
    else:
        row.delete()
    with pytest.raises(RunOwnershipLostError):
        RunHandoverRepository.store_ready(leaving)
    root.refresh_from_db()
    assert (root.handover_status, root.worker_id) == ("", world.old)
    assert root.handover_state_encrypted == ""


def test_runs_wait_in_the_order_they_began_parents_before_subagents(world):
    root, other = world.ready(), world.ready()
    child = world.ready(root.session)
    grandchild = world.ready(child.session)
    beside = world.ready(root.session)
    world.run()

    assert RunHandoverRepository.list_ready_roots() == [
        root.session_id,
        other.session_id,
    ]
    for asked in (root, grandchild):
        tree = RunHandoverRepository.ready_tree(asked.session_id)
        assert [run.id for run in tree] in (
            [root.id, child.id, beside.id, grandchild.id],
            [root.id, beside.id, child.id, grandchild.id],
        )
    assert [run.id for run in RunHandoverRepository.ready_tree(other.session_id)] == [
        other.id
    ]
    assert RunHandoverRepository.ready_tree(uuid.uuid4()) == []


def test_a_subagent_without_its_parent_waits_on_its_own(world):
    root = world.run()
    child = world.ready(root.session)
    assert RunHandoverRepository.list_ready_roots() == [child.session_id]


def test_a_tree_is_adopted_in_one_step_and_its_state_used_once(world):
    root = world.ready()
    child = world.ready(root.session)
    RunHandoverRepository.mark_requested(world.old)
    tokens = {root.id: uuid.uuid4(), child.id: uuid.uuid4()}
    assert RunHandoverRepository.adopt(world.active, tokens)
    # Repeated because the first answer got lost.
    assert RunHandoverRepository.adopt(world.active, tokens)
    for run in (root, child):
        run.refresh_from_db()
        assert run.owner_token == tokens[run.id]
        assert run.worker_id == world.active
        assert (run.handover_status, run.handover_count) == ("", 1)
        assert run.handover_state_encrypted == ""
        assert run.handover_requested_at is None
    assert RunHandoverRepository.list_ready_roots() == []


def test_only_the_active_worker_adopts(world):
    run = world.ready()
    for worker in (world.old, world.worker("standby"), uuid.uuid4()):
        assert not RunHandoverRepository.may_adopt(worker)
        assert not RunHandoverRepository.adopt(worker, {run.id: uuid.uuid4()})
    assert RunHandoverRepository.may_adopt(world.active)
    run.refresh_from_db()
    assert run.handover_status == "ready"


def test_a_tree_with_a_run_that_does_not_wait_any_more_is_left_alone(world):
    root = world.ready()
    child = world.ready(root.session)
    HarnessRun.objects.filter(id=child.id).update(handover_status="")
    tokens = {root.id: uuid.uuid4(), child.id: uuid.uuid4()}
    assert not RunHandoverRepository.adopt(world.active, tokens)
    assert not RunHandoverRepository.adopt(world.active, {uuid.uuid4(): uuid.uuid4()})
    root.refresh_from_db()
    assert root.handover_status == "ready"


def test_what_was_asked_of_the_runs_is_noted_on_them(world):
    mine, ended = world.run(), world.run(status="completed")
    waiting, others = world.ready(), world.run(worker_id=world.active)
    assert RunHandoverRepository.mark_requested(world.old) == 1
    mine.refresh_from_db()
    assert mine.handover_status == "requested"
    assert mine.handover_requested_at is not None
    assert RunHandoverRepository.mark_kept(world.old) == 1
    mine.refresh_from_db()
    assert (mine.handover_status, mine.handover_requested_at) == ("", None)
    for run in (ended, others):
        run.refresh_from_db()
        assert run.handover_status == ""
    waiting.refresh_from_db()
    assert waiting.handover_status == "ready"


def test_looking_for_waiting_runs_is_cheap(world, django_assert_num_queries):
    root = world.ready()
    for _ in range(3):
        world.ready(root.session)
    with django_assert_num_queries(1):
        RunHandoverRepository.list_ready_roots()
    with django_assert_num_queries(2):
        rows = RunHandoverRepository.ready_tree(root.session_id)
        assert {run.session.parent_id for run in rows} == {None, root.session_id}
    assert connection.vendor == "postgresql"

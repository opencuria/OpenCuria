"""Which turns recovery ended, and how a missing answer link is repaired."""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest

from apps.harness.models.sessions import HarnessMessage
from apps.harness.repositories.engine_runs import INTERRUPTED_ERROR
from apps.harness.repositories.run_recovery import RunRecoveryRepository
from apps.harness.runs.recovery import (
    RESTARTED_ERROR,
    RunRecoveryService,
    is_lost_turn,
)

SESSION = uuid.uuid4()


class _Repository(RunRecoveryRepository):
    """Records what recovery asks for; answers configured per test."""

    calls: list[tuple[object, ...]] = []
    assistant: HarnessMessage | None = None

    @classmethod
    def settle_unowned(cls, *, at: datetime, error: str) -> int:
        cls.calls.append(("settle", error))
        return 2

    @staticmethod
    def first_assistant(session_id: uuid.UUID) -> HarnessMessage | None:
        _Repository.calls.append(("first_assistant", session_id))
        return _Repository.assistant

    @staticmethod
    def awaits_admission(session_id: uuid.UUID) -> bool:
        _Repository.calls.append(("awaits_admission", session_id))
        return True


@pytest.fixture
def service() -> RunRecoveryService:
    _Repository.calls = []
    _Repository.assistant = None
    return RunRecoveryService(_Repository)


def test_the_linked_assistant_wins_and_a_missing_link_is_repaired(service):
    linked = HarnessMessage(id=uuid.uuid4())
    repaired = HarnessMessage(id=uuid.uuid4())
    _Repository.assistant = repaired
    assert service.find_assistant(SESSION, linked) is linked
    assert service.find_assistant(SESSION, None) is repaired
    assert service.find_assistant(None, None) is None
    assert _Repository.calls == [("first_assistant", SESSION)]


def test_settled_answers_name_the_lost_worker(service):
    assert service.settle_unowned() == 2
    assert _Repository.calls == [
        ("settle", "Execution worker restarted before the run completed")
    ]


def test_only_an_existing_session_can_wait_for_its_start(service):
    assert not service.awaits_admission(None)
    assert service.awaits_admission(SESSION)
    assert _Repository.calls == [("awaits_admission", SESSION)]


@pytest.mark.parametrize(
    ("finish", "error", "lost"),
    [
        ("aborted", INTERRUPTED_ERROR, True),
        ("aborted", RESTARTED_ERROR, True),
        ("aborted", "aborted by user", False),
        ("error", INTERRUPTED_ERROR, False),
        ("stop", "", False),
    ],
)
def test_a_lost_turn_is_told_apart_from_a_stopped_one(finish, error, lost):
    assert is_lost_turn(HarnessMessage(finish=finish, error=error)) is lost

"""Recovering a lost turn interrupts it and only the subtask trees it spawned."""

from __future__ import annotations

import uuid
from datetime import datetime

from django.utils import timezone

from apps.harness.models.sessions import HarnessMessage
from apps.harness.repositories.run_recovery import RunRecoveryRepository
from apps.harness.runs.recovery import RunRecoveryService

SESSION, MESSAGE, CHILD = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
AT = timezone.now()


class _Repository(RunRecoveryRepository):
    """Records what recovery persists; answers configured per test."""

    calls: list[tuple[object, ...]] = []
    descendants: set[uuid.UUID] = set()
    other_incomplete = False
    assistant: HarnessMessage | None = None

    @classmethod
    def recover_backend_restart(cls, *, at: datetime, error: str) -> int:
        cls.calls.append(("restart", error))
        return 2

    @staticmethod
    def first_assistant(session_id: uuid.UUID) -> HarnessMessage | None:
        _Repository.calls.append(("first_assistant", session_id))
        return _Repository.assistant

    @staticmethod
    def interrupt_message(message_id: uuid.UUID, *, at: datetime, error: str) -> None:
        _Repository.calls.append(("interrupt", message_id, error))

    @staticmethod
    def linked_descendant_ids(message_id: uuid.UUID) -> set[uuid.UUID]:
        return _Repository.descendants

    @staticmethod
    def interrupt_descendants(
        session_ids: set[uuid.UUID], *, at: datetime, error: str
    ) -> None:
        _Repository.calls.append(("descendants", frozenset(session_ids)))

    @staticmethod
    def has_other_incomplete_assistant(
        session_id: uuid.UUID, message_id: uuid.UUID | None
    ) -> bool:
        return _Repository.other_incomplete

    @staticmethod
    def idle_busy_session(session_id: uuid.UUID) -> None:
        _Repository.calls.append(("idle", session_id))

    @staticmethod
    def reject_pending_inputs(
        session_ids: set[uuid.UUID],
        *,
        at: datetime,
        message_id: uuid.UUID | None = None,
    ) -> None:
        _Repository.calls.append(("reject", frozenset(session_ids), message_id))


def _service(**answers: object) -> RunRecoveryService:
    _Repository.calls = []
    _Repository.descendants = set()
    _Repository.other_incomplete = False
    _Repository.assistant = None
    for name, value in answers.items():
        setattr(_Repository, name, value)
    return RunRecoveryService(_Repository)


def test_a_lost_root_turn_interrupts_its_subtasks_and_rejects_their_gates():
    _service(descendants={CHILD}).interrupt_turn(SESSION, MESSAGE, at=AT, error="lost")
    assert _Repository.calls == [
        ("interrupt", MESSAGE, "lost"),
        ("descendants", frozenset({CHILD})),
        ("reject", frozenset({CHILD}), None),
        ("idle", SESSION),
        ("reject", frozenset({SESSION}), MESSAGE),
    ]


def test_another_running_turn_keeps_the_session_busy():
    _service(other_incomplete=True).interrupt_turn(SESSION, MESSAGE, at=AT, error="x")
    assert ("idle", SESSION) not in _Repository.calls
    assert ("interrupt", MESSAGE, "x") in _Repository.calls


def test_a_turn_without_message_only_idles_the_session():
    _service().interrupt_turn(SESSION, None, at=AT, error="x")
    assert _Repository.calls == [("idle", SESSION)]


def test_the_linked_assistant_wins_and_a_missing_link_is_repaired():
    linked = HarnessMessage(id=uuid.uuid4())
    repaired = HarnessMessage(id=uuid.uuid4())
    service = _service(assistant=repaired)
    assert service.find_assistant(SESSION, linked) is linked
    assert service.find_assistant(SESSION, None) is repaired
    assert service.find_assistant(None, None) is None
    assert _Repository.calls == [("first_assistant", SESSION)]


def test_a_backend_restart_names_the_lost_worker():
    assert _service().recover_backend_restart() == 2
    assert _Repository.calls == [
        ("restart", "Execution worker restarted before the run completed")
    ]

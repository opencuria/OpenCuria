"""Only the current owner of a run changes anything: every other write fails."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from django.apps import apps
from django.db import transaction
from django.utils import timezone

from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.sessions import HarnessPart
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.repositories.commands import SteeringSnapshotRepository
from apps.harness.repositories.engine_transcripts import HarnessEngineRepository
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.provider_turns import ProviderTurnRepository
from apps.harness.repositories.run_fence import RunFence, RunOwnershipLostError
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.todos.domain import TodoItem
from apps.harness.todos.repositories import TodoRepository
from common.write_fence import (
    current_write_fence,
    fenced_write,
    hold_write_fence,
    write_fence,
)
from tests.apps.harness.execution.commands_fixtures import move, present, running

pytestmark = pytest.mark.django_db(transaction=True)


def _rows() -> dict[str, list[dict[str, Any]]]:
    """Everything the harness has stored."""
    return {
        model.__name__: list(model.objects.order_by("pk").values())
        for model in apps.get_app_config("harness").get_models()
    }


class Turn:
    """A run with something of every kind that its worker may still change."""

    def __init__(self, session: Any) -> None:
        self.session = session
        self.run = running(session, present())
        self.fence = RunFence(self.run.id, self.run.owner_token)
        self.message = self.run.assistant_message
        self.user_message = HarnessMessageRepository.create(
            session_id=session.id, role="user", content="hello"
        )
        self.part = HarnessPart.objects.create(
            message=self.message, type="tool", state="running", call_id="call-1"
        )
        self.gate = PermissionRequestRepository.create(**self.gate_fields())
        self.question = QuestionRequestRepository.create(**self.question_fields())
        with transaction.atomic():
            self.provider_turn = ProviderTurnRepository.create(
                assistant_message_id=self.message.id,
                organization_id=session.organization_id,
                user_id=None,
                account_ids={},
            )

    def gate_fields(self) -> dict[str, Any]:
        return {
            "organization_id": self.session.organization_id,
            "workspace_id": self.session.workspace_id,
            "session_id": self.session.id,
            "message_id": self.message.id,
            "tool": "bash",
            "pattern": "ls",
        }

    def question_fields(self) -> dict[str, Any]:
        return {
            "organization_id": self.session.organization_id,
            "workspace_id": self.session.workspace_id,
            "session_id": self.session.id,
            "message_id": self.message.id,
            "questions": [{"question": "Why?"}],
        }


Write = Callable[[Turn], object]
WRITES: dict[str, Write] = {}


def _write(write: Write) -> Write:
    WRITES[write.__name__.strip("_")] = write
    return write


@_write
def _new_message(turn: Turn) -> object:
    return HarnessMessageRepository.create(session_id=turn.session.id, role="user")


@_write
def _content(turn: Turn) -> object:
    return HarnessMessageRepository.append_content(turn.message, "late")


@_write
def _message_end(turn: Turn) -> object:
    return HarnessMessageRepository.complete(turn.message, finish="stop")


@_write
def _usage(turn: Turn) -> object:
    return HarnessMessageRepository.add_usage(turn.message, prompt_tokens=7)


@_write
def _session_usage(turn: Turn) -> object:
    return HarnessSessionRepository.add_usage(turn.session, cost=1.5)


@_write
def _session_status(turn: Turn) -> object:
    return HarnessSessionRepository.mark_status(turn.session, "idle")


@_write
def _session_model(turn: Turn) -> object:
    return HarnessSessionRepository.set_model(turn.session, "other-model")


@_write
def _subagent_session(turn: Turn) -> object:
    return HarnessSessionRepository.create(
        workspace_id=turn.session.workspace_id,
        organization_id=turn.session.organization_id,
        parent_id=turn.session.id,
    )


@_write
def _part_output(turn: Turn) -> object:
    return HarnessPartRepository.append_output(turn.part, "late output")


@_write
def _part_output_by_id(turn: Turn) -> object:
    return HarnessPartRepository.append_output_by_id(turn.part.id, "late output")


@_write
def _part_state(turn: Turn) -> object:
    return HarnessPartRepository.mark_state(turn.part, "completed")


@_write
def _part_input(turn: Turn) -> object:
    return HarnessPartRepository.set_input(turn.part, {"command": "rm"})


@_write
def _permission(turn: Turn) -> object:
    return PermissionRequestRepository.create(**turn.gate_fields())


@_write
def _permission_answer(turn: Turn) -> object:
    return PermissionRequestRepository.mark_resolved(
        turn.gate, approved=True, remember="once"
    )


@_write
def _question(turn: Turn) -> object:
    return QuestionRequestRepository.create(**turn.question_fields())


@_write
def _transcript(turn: Turn) -> object:
    return HarnessEngineRepository.append_transcript_entries(
        turn.session.id,
        external_session_id="ext-1",
        subpath="",
        entries=[{"uuid": str(uuid.uuid4()), "type": "user"}],
    )


@_write
def _transcript_reset(turn: Turn) -> object:
    return HarnessEngineRepository.clear_transcript(turn.session.id)


@_write
def _provider_turn(turn: Turn) -> object:
    with ProviderTurnRepository.admission_transaction():
        return ProviderTurnRepository.create(
            assistant_message_id=turn.user_message.id,
            organization_id=turn.session.organization_id,
            user_id=None,
            account_ids={},
        )


@_write
def _todos(turn: Turn) -> object:
    return TodoRepository().save(
        str(turn.session.id), [TodoItem(content="x", status="pending")]
    )


@_write
def _steering_queue(turn: Turn) -> object:
    return SteeringSnapshotRepository.set(turn.session.id, [{"id": "1"}])


@pytest.mark.parametrize("name", WRITES)
def test_no_write_of_a_former_owner_reaches_the_database(name, harness_session) -> None:
    """The run was taken over while this worker stood still."""
    turn = Turn(harness_session)
    write = WRITES[name]
    successor = present()
    move(turn.run, successor)
    before = _rows()
    with write_fence(turn.fence), pytest.raises(RunOwnershipLostError):
        write(turn)
    assert _rows() == before
    assert turn.fence.lost

    # The same write is fine for the owner, and for code that is in no run.
    turn.run.refresh_from_db()
    with write_fence(RunFence(turn.run.id, turn.run.owner_token)):
        write(turn)
    assert current_write_fence() is None


@pytest.mark.parametrize("reason", ["taken over", "deleted"])
def test_a_lost_run_is_told_by_its_code(harness_session, reason) -> None:
    turn = Turn(harness_session)
    if reason == "deleted":
        HarnessRun.objects.all().delete()
    else:
        move(turn.run, uuid.uuid4())
    with (
        write_fence(turn.fence),
        pytest.raises(RunOwnershipLostError) as raised,
        fenced_write(),
    ):
        raise AssertionError("must not be entered")
    assert raised.value.code == "run_ownership_lost"


def test_a_closing_run_still_belongs_to_its_owner(harness_session) -> None:
    """The owner stores the end of the answer while it cleans up."""
    turn = Turn(harness_session)
    HarnessRun.objects.filter(id=turn.run.id).update(
        status="closing", heartbeat_at=timezone.now()
    )
    with write_fence(turn.fence), transaction.atomic():
        hold_write_fence()
    assert not turn.fence.lost

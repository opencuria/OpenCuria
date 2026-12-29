"""A message nobody waits for goes on until the chat has it."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from structlog.testing import capture_logs

from apps.harness.contracts.commands import CommandResult, failure
from apps.harness.contracts.left_messages import LEFT_MESSAGE_KEPT_FOR, left_start
from apps.harness.contracts.runs import StartRunOptions
from apps.harness.models.commands import HarnessCommand
from apps.harness.models.sessions import HarnessMessageRole
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.repositories.execution_workers import (
    ExecutionWorkerRepository as Workers,
)
from apps.harness.repositories.messages import HarnessMessageRepository
from tests.apps.harness.execution.commands_fixtures import claim, failure_code, present
from tests.apps.harness.support.helpers import create_session

pytestmark = pytest.mark.django_db(transaction=True)

BUSY = failure("conflict", "The chat works already")
INTERRUPTED = failure("execution_interrupted", "stopped")


class Chat:
    """One chat, a message somebody left for it, and the worker."""

    def __init__(self, workspace: Any) -> None:
        self.id = create_session(workspace).id
        self.worker = present()
        self.message = Commands.enqueue(
            "start", left_start(self.id, "one more thing", StartRunOptions(user_id=7))
        )

    def settle(self, result: CommandResult) -> HarnessCommand:
        """Claim the message, let the claim end with *result*, return the request."""
        assert Commands.settle(claim(self.worker), result)
        return Commands.get(self.message.id)

    def store_message(self) -> None:
        HarnessMessageRepository.create(
            session_id=self.id, role=HarnessMessageRole.USER, content="another one"
        )


@pytest.fixture
def chat(harness_workspace: Any) -> Chat:
    return Chat(harness_workspace)


def test_a_busy_chat_gets_the_message_as_a_steer_in_its_old_place(chat) -> None:
    chat.store_message()  # of the turn the chat is in
    request = chat.settle(BUSY)
    assert (request.kind, request.state) == ("steer", "queued")
    assert request.created_at == chat.message.created_at
    payload = Commands.decode_payload(request)
    assert (payload["prompt"], payload["user_id"]) == ("one more thing", 7)

    # The turn ended meanwhile.
    request = chat.settle(failure("no_active_run", "Nothing to steer"))
    assert (request.kind, request.state) == ("start", "queued")
    request = chat.settle({"ok": True, "value": "reply"})
    assert (request.state, request.payload_encrypted) == ("completed", "")


def test_an_interrupted_start_is_repeated_unless_the_chat_shows_it(chat) -> None:
    request = chat.settle(INTERRUPTED)
    assert (request.kind, request.state) == ("start", "queued")

    claimed = claim(chat.worker)
    chat.store_message()
    assert Commands.settle(claimed, INTERRUPTED)
    assert Commands.get(claimed.id).state == "completed"


def test_the_start_of_a_worker_that_died_is_repeated_by_the_next(chat) -> None:
    claim(chat.worker)
    Workers.leave(chat.worker)
    assert Commands.interrupt_claimed() == 1
    assert claim(present()).id == chat.message.id


@pytest.mark.parametrize("result", [BUSY, INTERRUPTED])
def test_a_later_stop_ends_the_message_too(chat, result) -> None:
    claimed = claim(chat.worker)
    Commands.enqueue("abort", {"session_id": str(chat.id)})
    assert Commands.settle(claimed, result)
    request = Commands.get(claimed.id)
    assert failure_code(request) == result["error"]["code"]


def test_a_message_that_is_refused_for_good_ends_with_a_log_entry(chat) -> None:
    with capture_logs() as logs:
        request = chat.settle(failure("not_found", "The chat is gone"))
    assert failure_code(request) == "not_found"
    assert [(log["event"], log["code"]) for log in logs] == [
        ("harness_left_message_ended", "not_found")
    ]


def test_a_chat_that_never_takes_the_message_is_not_asked_forever(chat) -> None:
    HarnessCommand.objects.filter(id=chat.message.id).update(
        created_at=timezone.now() - LEFT_MESSAGE_KEPT_FOR - timedelta(seconds=1)
    )
    with capture_logs() as logs:
        request = chat.settle(BUSY)
    assert failure_code(request) == "conflict"
    assert [log["event"] for log in logs] == ["harness_left_message_given_up"]


def test_a_request_somebody_waits_for_ends_with_its_first_failure(chat) -> None:
    claim(chat.worker)
    waiting = Commands.enqueue("start", {"session_id": str(chat.id), "prompt": "hello"})
    claimed = claim(chat.worker)
    assert claimed.id == waiting.id
    assert Commands.settle(claimed, BUSY)
    assert failure_code(Commands.get(waiting.id)) == "conflict"


def test_an_unreadable_request_gets_the_failure_as_its_reply(chat) -> None:
    HarnessCommand.objects.filter(id=chat.message.id).update(payload_encrypted="torn")
    request = chat.settle(failure("execution_failed", "Execution request failed"))
    assert failure_code(request) == "execution_failed"


@pytest.mark.parametrize("stopped", [False, True])
def test_a_repeated_settlement_spares_the_next_claim_of_the_same_worker(
    chat, stopped
) -> None:
    """The first one was committed, but its answer got lost."""
    first = claim(chat.worker)
    assert Commands.settle(first, BUSY)
    second = claim(chat.worker)
    if stopped:
        Commands.enqueue("abort", {"session_id": str(chat.id)})
    assert not Commands.settle(first, BUSY)
    current = Commands.get(first.id)
    assert (current.kind, current.state) == ("steer", "claimed")
    assert current.claimed_at == second.claimed_at


def test_only_the_claimant_decides_how_a_request_goes_on(chat) -> None:
    claimed = claim(chat.worker)
    Workers.leave(chat.worker)
    Commands.interrupt_claimed()
    next_claim = claim(present())
    assert not Commands.settle(claimed, BUSY)
    assert not Commands.settle(claimed, {"ok": True, "value": "late"})
    current = Commands.get(claimed.id)
    assert (current.state, current.owner_id) == ("claimed", next_claim.owner_id)
    assert not Commands.settle(HarnessCommand(id=uuid.uuid4()), BUSY)

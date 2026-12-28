"""A client's message is stored in one request, however often the client sends it."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.harness.contracts.commands import CommandResult, failure
from apps.harness.contracts.left_messages import left_start
from apps.harness.contracts.runs import StartRunOptions
from apps.harness.models.commands import HarnessCommand
from apps.harness.models.sessions import HarnessMessageRole
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.repositories.commands import MessageState
from apps.harness.repositories.execution_workers import (
    ExecutionWorkerRepository as Workers,
)
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from tests.apps.harness.execution.commands_fixtures import claim, failure_code, present
from tests.apps.harness.support.helpers import create_session
from tests.support.row_locks import race_behind_lock

pytestmark = pytest.mark.django_db(transaction=True)

DONE: CommandResult = {"ok": True, "value": "reply"}
FAILED = failure("execution_failed", "Execution request failed")
INTERRUPTED = failure("execution_interrupted", "died")
#: What a worker answers that failed before a run had the steer.
UNDELIVERED: CommandResult = {
    "ok": False,
    "error": {**FAILED["error"], "undelivered": True},
}


class Chat:
    """One chat, one message a client sends into it, and the worker."""

    def __init__(self, workspace: Any) -> None:
        self.id = create_session(workspace).id
        self.message_id = uuid.uuid4()
        self.worker = present()

    def send(
        self, kind: str = "start", *, message_id: uuid.UUID | None = None
    ) -> HarnessCommand:
        return Commands.enqueue_message(
            kind,
            {"session_id": str(self.id), "prompt": "hello"},
            self.id,
            message_id or self.message_id,
        )

    def control(self, kind: str) -> HarnessCommand:
        return Commands.enqueue(kind, {"session_id": str(self.id)})

    def leave(self, *messages: uuid.UUID) -> HarnessCommand:
        """Leave accepted messages for the next turn, as a turn that ends does."""
        options = StartRunOptions(client_message_ids=[str(one) for one in messages])
        payload = left_start(self.id, "hello", options)
        return Commands.enqueue("start", payload, self.id)

    def store_message(self, *messages: uuid.UUID) -> None:
        HarnessMessageRepository.create(
            session_id=self.id,
            role=HarnessMessageRole.USER,
            content="hello",
            client_message_ids=[str(one) for one in messages],
        )

    def store_steer(self, message: uuid.UUID) -> None:
        turn = HarnessMessageRepository.create(
            session_id=self.id, role=HarnessMessageRole.ASSISTANT
        )
        HarnessPartRepository.create(
            message_id=turn.id,
            type="steer",
            state="completed",
            output="hello",
            meta={"client_message_ids": [str(message)]},
        )

    def finish(self, command: HarnessCommand, result: CommandResult = DONE) -> None:
        assert Commands.complete(command.id, self.worker, result)

    def claimed(self, command: HarnessCommand) -> HarnessCommand:
        assert claim(self.worker).id == command.id
        return command

    def is_taken(self) -> bool:
        return Commands.is_message_taken(self.id, self.message_id)


@pytest.fixture
def chat(harness_workspace) -> Chat:
    return Chat(harness_workspace)


def _stored() -> int:
    return HarnessCommand.objects.count()


def test_a_repeat_joins_the_request_at_every_stage(chat: Chat) -> None:
    assert not chat.is_taken()
    first = chat.send()
    assert chat.is_taken()
    assert chat.send().id == first.id
    assert claim(chat.worker).id == first.id
    assert chat.send().state == HarnessCommand.State.CLAIMED
    chat.finish(first)
    repeat = chat.send()
    assert (repeat.id, repeat.state) == (first.id, HarnessCommand.State.COMPLETED)
    assert Commands.decode_result(repeat) == DONE
    assert _stored() == 1


def test_the_first_request_keeps_its_kind_and_words(chat: Chat) -> None:
    first = chat.send("start")
    joined = Commands.enqueue_message(
        "steer",
        {"session_id": str(chat.id), "prompt": "other words"},
        chat.id,
        chat.message_id,
    )
    assert (joined.id, joined.kind) == (first.id, "start")
    assert Commands.decode_payload(joined)["prompt"] == "hello"


def test_another_message_or_chat_is_a_request_of_its_own(
    chat: Chat, harness_workspace: Any
) -> None:
    other = create_session(harness_workspace)
    requests = {
        chat.send().id,
        chat.send(message_id=uuid.uuid4()).id,
        Commands.enqueue_message(
            "start",
            {"session_id": str(other.id), "prompt": "hello"},
            other.id,
            chat.message_id,
        ).id,
        # Requests without a client's id are never joined.
        Commands.enqueue("start", {"session_id": str(chat.id)}).id,
        Commands.enqueue("start", {"session_id": str(chat.id)}).id,
    }
    assert len(requests) == _stored() == 5


def test_messages_sent_at_once_end_in_one_request(chat: Chat) -> None:
    stored = [
        command.id
        for command in race_behind_lock(chat.send, [chat.send, chat.send, chat.send])
    ]
    assert stored == [HarnessCommand.objects.get().id] * 3


@pytest.mark.parametrize(
    ("kind", "code"),
    [
        ("start", "conflict"),
        ("steer", "no_active_run"),
        ("steer", "steer_queue_full"),
    ],
)
def test_a_refused_message_can_be_sent_another_way(
    chat: Chat, kind: str, code: str
) -> None:
    """The chat worked already, or had no turn that took it: nothing changed."""
    refused = chat.send(kind)
    claim(chat.worker)
    # The turn that refused it writes messages of its own meanwhile.
    chat.store_message()
    chat.finish(refused, failure(code, "Refused"))
    assert not chat.is_taken()
    other = "steer" if kind == "start" else "start"
    sent = chat.send(other)
    assert (sent.id != refused.id, sent.kind, sent.state) == (True, other, "queued")
    assert chat.is_taken()
    assert chat.send(other).id == sent.id
    # The refusal stays readable for whoever still waits for it.
    assert failure_code(Commands.get(refused.id)) == code


@pytest.mark.parametrize("kind", ["start", "edit"])
def test_a_worker_that_died_early_gives_the_message_back(chat: Chat, kind: str) -> None:
    lost = chat.send(kind)
    claim(chat.worker)
    Workers.leave(chat.worker)
    assert Commands.interrupt_claimed() == 1
    assert not chat.is_taken()
    assert chat.send(kind).id != lost.id


def test_a_worker_that_died_with_the_message_stored_does_not_repeat_it(
    chat: Chat,
) -> None:
    first = chat.send()
    claim(chat.worker)
    chat.store_message(chat.message_id)
    Workers.leave(chat.worker)
    assert Commands.interrupt_claimed() == 1
    assert chat.is_taken()
    assert chat.send().id == first.id
    assert failure_code(chat.send()) == "execution_interrupted"


def test_messages_of_other_turns_do_not_count_as_this_one(chat: Chat) -> None:
    chat.store_message()
    failed = chat.send()
    claim(chat.worker)
    # Another device was quicker, which is why this one found no provider.
    chat.store_message(uuid.uuid4())
    chat.finish(failed, failure("execution_failed", "No provider"))
    chat.store_message()
    assert chat.send().id != failed.id


@pytest.mark.parametrize("stored", ["nothing", "another", "one of two", "itself"])
def test_a_left_message_of_a_dead_worker_goes_on_until_the_chat_shows_it(
    chat: Chat, stored: str
) -> None:
    """Nobody would send it again, and a message of somebody else is not it."""
    one, two = uuid.uuid4(), uuid.uuid4()
    left = chat.leave(one, two)
    claim(chat.worker)
    match stored:
        case "another":
            chat.store_message(uuid.uuid4())
        case "one of two":
            chat.store_message(one)
        case "itself":
            chat.store_message(one, two)
        case _:
            pass
    Workers.leave(chat.worker)
    Commands.interrupt_claimed()
    state = Commands.get(left.id).state
    assert state == ("completed" if stored == "itself" else "queued")


def test_a_request_without_ids_is_known_by_the_time_of_its_message(chat: Chat) -> None:
    left = chat.leave()
    claim(chat.worker)
    chat.store_message()
    Workers.leave(chat.worker)
    Commands.interrupt_claimed()
    assert Commands.get(left.id).state == "completed"


def test_a_steer_whose_worker_died_is_not_sent_again(chat: Chat) -> None:
    """Nobody knows whether the run took it."""
    steer = chat.send("steer")
    claim(chat.worker)
    Workers.leave(chat.worker)
    Commands.interrupt_claimed()
    assert chat.is_taken()
    assert chat.send("steer").id == steer.id


@pytest.mark.parametrize("kind", ["steer", "start"])
def test_a_steer_that_failed_before_a_run_had_it_can_be_sent_again(
    chat: Chat, kind: str
) -> None:
    failed = chat.send("steer")
    chat.finish(chat.claimed(failed), UNDELIVERED)
    assert not chat.is_taken()
    again = chat.send(kind)
    assert (again.id != failed.id, again.kind, again.state) == (True, kind, "queued")
    assert chat.send(kind).id == again.id


@pytest.mark.parametrize("code", ["execution_failed", "run_ownership_lost"])
def test_a_failed_steer_that_a_run_may_have_is_not_sent_again(
    chat: Chat, code: str
) -> None:
    """Workers of earlier releases also failed after the run had taken it."""
    failed = chat.send("steer")
    chat.finish(chat.claimed(failed), failure(code, "Failed"))
    assert chat.is_taken()
    assert chat.send("steer").id == failed.id


@pytest.mark.parametrize("control", ["abort", "delete"])
@pytest.mark.parametrize(
    ("kind", "result"), [("start", FAILED), ("edit", FAILED), ("steer", UNDELIVERED)]
)
def test_a_stop_after_a_failure_does_not_hold_the_message_back(
    chat: Chat, kind: str, result: CommandResult, control: str
) -> None:
    """It stopped another turn: the one of this message never began."""
    failed = chat.send(kind)
    chat.finish(chat.claimed(failed), result)
    chat.control(control)
    assert not chat.is_taken()
    assert chat.send(kind).id != failed.id


@pytest.mark.parametrize(
    ("kind", "result"), [("start", FAILED), ("edit", FAILED), ("steer", UNDELIVERED)]
)
def test_a_message_that_failed_after_a_stop_stays_stopped(
    chat: Chat, kind: str, result: CommandResult
) -> None:
    failed = chat.claimed(chat.send(kind))
    chat.control("abort")
    chat.finish(failed, result)
    assert chat.is_taken()
    assert chat.send(kind).id == failed.id


def test_a_stop_after_an_interruption_ends_the_message(chat: Chat) -> None:
    """When the worker died is unknown: the stop may have been meant for it."""
    lost = chat.send()
    chat.finish(chat.claimed(lost), INTERRUPTED)
    chat.control("abort")
    assert chat.is_taken()
    assert chat.send().id == lost.id


def test_the_state_of_a_message_follows_its_request(chat: Chat) -> None:
    def state() -> MessageState:
        return Commands.message_state(chat.id, chat.message_id)

    assert state() is MessageState.FREE
    first = chat.send("steer")
    assert state() is MessageState.ON_ITS_WAY
    chat.claimed(first)
    assert state() is MessageState.ON_ITS_WAY
    chat.finish(first, failure("no_active_run", "Refused"))
    assert state() is MessageState.FREE
    chat.finish(chat.claimed(chat.send("start")))
    assert state() is MessageState.ARRIVED


@pytest.mark.parametrize(
    ("shown", "state"),
    [
        ("nothing", MessageState.CUT_OFF),
        ("another", MessageState.CUT_OFF),
        ("prompt", MessageState.ARRIVED),
        ("steer", MessageState.ARRIVED),
    ],
)
def test_an_interrupted_message_arrived_if_the_chat_shows_it(
    chat: Chat, shown: str, state: MessageState
) -> None:
    lost = chat.send("steer")
    match shown:
        case "another":
            chat.store_steer(uuid.uuid4())
        case "prompt":
            chat.store_message(chat.message_id)
        case "steer":
            chat.store_steer(chat.message_id)
        case _:
            pass
    chat.finish(chat.claimed(lost), INTERRUPTED)
    assert Commands.message_state(chat.id, chat.message_id) is state


@pytest.mark.parametrize("control", ["abort", "delete"])
def test_a_message_the_user_stopped_stays_stopped(chat: Chat, control: str) -> None:
    waiting = chat.send()
    stop = chat.control(control)
    assert claim(chat.worker, allowed_kinds={control}).id == stop.id
    chat.finish(stop)
    assert failure_code(chat.send()) == "execution_superseded"
    assert chat.send().id == waiting.id
    assert chat.is_taken()


def test_a_message_withdrawn_unclaimed_can_be_sent_again(chat: Chat) -> None:
    waiting = chat.send()
    assert Commands.withdraw(waiting.id)
    assert not chat.is_taken()
    assert chat.send().id != waiting.id


def test_unknown_kinds_are_refused_before_anything_is_stored(chat: Chat) -> None:
    with pytest.raises(ValueError, match="Unknown harness command"):
        chat.send("reboot")
    with pytest.raises(ValueError, match="does not match payload"):
        Commands.enqueue_message(
            "start", {"session_id": str(uuid.uuid4())}, chat.id, chat.message_id
        )
    assert _stored() == 0


@pytest.mark.parametrize("delivered", [None, DONE, failure("internal", "boom")])
def test_the_id_of_a_withdrawn_message_is_used_up(
    chat: Chat, delivered: CommandResult | None
) -> None:
    if delivered is not None:
        chat.finish(chat.claimed(chat.send()), delivered)
    Commands.use_up(chat.id, chat.message_id)
    assert chat.is_taken()
    repeat = chat.send()
    assert Commands.decode_result(repeat) == {"ok": True, "value": None}
    # Nobody has to carry it out.
    assert Commands.claim(chat.worker) is None


@pytest.mark.parametrize("kind", ["abort", "withdraw", "permission", "question"])
def test_a_change_is_made_once_and_again_only_after_a_failure(
    chat: Chat, kind: str
) -> None:
    first = chat.send(kind)
    chat.finish(chat.claimed(first))
    assert chat.send(kind).id == first.id
    failed = chat.send(kind, message_id=uuid.uuid4())
    chat.message_id = failed.client_message_id or chat.message_id
    chat.finish(chat.claimed(failed), failure("execution_interrupted", "died"))
    again = chat.send(kind)
    assert again.id != failed.id
    assert again.state == HarnessCommand.State.QUEUED

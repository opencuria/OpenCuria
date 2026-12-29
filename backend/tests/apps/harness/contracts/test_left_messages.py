"""How the request of a message nobody waits for goes on after a failure."""

from __future__ import annotations

import uuid

import pytest

from apps.harness.contracts.commands import (
    FAILED_CODE,
    INTERRUPTED_CODE,
    StartCommand,
)
from apps.harness.contracts.left_messages import (
    is_left,
    left_start,
    next_request,
    pause_before_next,
)
from apps.harness.contracts.runs import StartRunOptions
from apps.harness.json_types import JsonObject

CHAT = uuid.uuid4()
STEER: JsonObject = {
    "session_id": str(CHAT),
    "prompt": "one more thing",
    "user_id": 7,
    "skill_ids": ["s-1"],
    "client_message_ids": ["m-1"],
    "left": True,
}


@pytest.fixture
def start() -> JsonObject:
    options = StartRunOptions(
        organization_id=uuid.uuid4(),
        user_id=7,
        skill_ids=["s-1"],
        client_message_ids=["m-1"],
    )
    return left_start(CHAT, "one more thing", options)


def test_a_left_start_is_a_start_with_a_mark(start) -> None:
    assert is_left(start)
    assert set(start) == set(StartCommand.__annotations__) - {"expected_settings"}
    assert not is_left({"session_id": str(CHAT), "prompt": "somebody waits"})


@pytest.mark.parametrize("code", ["conflict", FAILED_CODE])
def test_a_start_that_did_not_come_about_is_offered_to_the_turn(start, code) -> None:
    assert next_request("start", start, code) == ("steer", STEER)


@pytest.mark.parametrize("code", ["no_active_run", "steer_queue_full"])
def test_a_steer_no_turn_took_becomes_a_start(code) -> None:
    following = next_request("steer", STEER, code)
    options = StartRunOptions(user_id=7, skill_ids=["s-1"], client_message_ids=["m-1"])
    assert following == ("start", left_start(CHAT, "one more thing", options))


def test_only_an_interrupted_start_is_repeated_as_it_is(start) -> None:
    assert next_request("start", start, INTERRUPTED_CODE) == ("start", start)
    assert next_request("steer", STEER, INTERRUPTED_CODE) is None


@pytest.mark.parametrize("code", ["not_found", "invalid_request"])
def test_a_refusal_for_good_is_the_end(start, code) -> None:
    assert next_request("start", start, code) is None
    assert next_request("steer", STEER, code) is None


def test_a_request_somebody_waits_for_never_goes_on() -> None:
    for kind in ("start", "steer"):
        payload: JsonObject = {"session_id": str(CHAT), "prompt": "hello"}
        assert next_request(kind, payload, "conflict") is None


def test_the_pause_grows_with_the_time_the_chat_needs() -> None:
    pauses = [pause_before_next(age) for age in (0, 5, 100, 100_000)]
    assert pauses == [1, 1, 10, 60]

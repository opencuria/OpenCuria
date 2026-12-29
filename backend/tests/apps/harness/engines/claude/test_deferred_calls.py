"""Tests for the calls that were put off and come back."""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.engines.claude.deferred_calls import (
    DeferredCall,
    DeferredCalls,
    call_identity,
)


def _identity(command: str) -> str:
    return call_identity("Bash", {"command": command})


def _call(call_id: str, command: str, **facts: Any) -> DeferredCall:
    facts.setdefault("queued", True)
    return DeferredCall(
        call_id, call_id, "Bash", _identity(command), "bash", 1, **facts
    )


@pytest.mark.parametrize(
    ("other", "same"),
    [
        ({"command": "ls", "description": "worded anew"}, True),
        ({"command": "ls -a", "description": "list"}, False),
    ],
)
def test_only_the_same_call_has_the_same_identity(other, same):
    first = call_identity("Bash", {"command": "ls", "description": "list"})
    assert (call_identity("Bash", other) == first) is same
    assert call_identity("Read", {"command": "ls"}) != first


def test_the_cli_comes_back_with_the_id_and_the_model_with_a_new_one():
    calls = DeferredCalls([_call("a", "ls"), _call("b", "pwd")])
    pending = calls.find("a", "Bash", _identity("something else"))
    assert pending is not None
    assert pending.public_id == "a"
    calls.remove(pending)
    asked_again = calls.find("c", "Bash", _identity("pwd"))
    assert asked_again is not None
    assert (asked_again.id, asked_again.public_id) == ("c", "b")
    calls.remove(asked_again)
    assert len(calls) == 0
    assert calls.find("d", "Bash", _identity("pwd")) is None


def test_a_call_nobody_was_asked_about_may_come_back_changed():
    calls = DeferredCalls([_call("a", "ls"), _call("b", "pwd")])
    exact = calls.find("c", "Bash", _identity("pwd"))
    assert exact is not None
    assert exact.public_id == "b"
    changed = calls.find("c", "Bash", _identity("ls -a"))
    assert changed is not None
    assert changed.public_id == "a"
    assert calls.find("c", "Read", _identity("ls")) is None


@pytest.mark.parametrize("fact", ["asked", "started"])
def test_an_answer_of_the_user_is_only_for_the_very_same_call(fact):
    calls = DeferredCalls([_call("a", "rm x", **{fact: True})])
    assert calls.find("b", "Bash", _identity("rm y")) is None
    same = calls.find("b", "Bash", _identity("rm x"))
    assert same is not None
    assert same.public_id == "a"


def test_calls_of_one_message_are_never_the_same_call():
    """A model may ask for one command twice in a message."""
    calls = DeferredCalls()
    calls.add(_call("a", "ls"))
    assert calls.find("b", "Bash", _identity("ls")) is None
    assert not calls.expects("Bash")
    calls.add(_call("b", "ls"))
    calls.message_began()
    assert calls.expects("Bash")
    again = calls.find("c", "Bash", _identity("ls"))
    assert again is not None
    assert again.public_id == "a"


def test_only_a_call_the_chat_shows_is_expected_back():
    assert not DeferredCalls([_call("a", "ls", queued=False)]).expects("Bash")
    shown = DeferredCalls([_call("a", "ls")])
    assert shown.expects("Bash")
    assert not shown.expects("Read")


def test_the_model_passes_a_call_over_with_its_second_message():
    """The first one may ask for it again; the user's answer waits for the end."""
    asked = _call("a", "rm x", asked=True)
    calls = DeferredCalls([asked, _call("b", "ls")])
    assert calls.message_began() == []
    assert calls.message_began() == [_call("b", "ls")]
    assert list(calls) == [asked]
    assert calls.message_began() == []
    assert calls.drain() == [asked]
    assert list(calls) == []


def test_a_call_that_is_put_off_again_has_the_next_message_to_come_back():
    calls = DeferredCalls([_call("a", "ls")])
    calls.message_began()
    calls.add(_call("b", "pwd"))
    assert calls.message_began() == []
    assert len(calls.message_began()) == 2


def test_a_call_is_taken_by_the_id_of_the_cli_once():
    calls = DeferredCalls([_call("a", "ls")])
    assert calls.take("b") is None
    assert calls.take("a") == _call("a", "ls")
    assert calls.take("a") is None

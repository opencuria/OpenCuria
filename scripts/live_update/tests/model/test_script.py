"""Tests for the scripts of the stand-in model."""

import json

import pytest

from live_update.model.script import (
    Call,
    Progress,
    Script,
    Step,
    find,
    key_of,
)

EFFECT = Call("effect", "one", "/workspace/go")
SCRIPT = Script("turn", (Step(words=2, calls=(EFFECT,)), Step(words=1)))


def test_a_script_is_found_in_the_message_a_program_wrapped():
    text = f"<context>SCRIPT of a user</context>\n{SCRIPT.prompt}\n<reminder/>"

    assert find(text) == SCRIPT


def test_the_last_script_of_a_message_counts():
    later = Script("later", (Step(),))

    assert find(f"{SCRIPT.prompt}\n{later.prompt}") == later


def test_a_script_may_hold_the_prompt_of_a_subagent():
    task = Call("task", "child", prompt=SCRIPT.prompt)
    parent = Script("parent", (Step(calls=(task,)),))

    assert find(parent.prompt) == parent


@pytest.mark.parametrize("text", ["", "Please write a title", "STEER left"])
def test_other_messages_have_none(text):
    assert find(text) is None


def test_a_broken_script_is_no_quiet_success():
    with pytest.raises(json.JSONDecodeError):
        find('SCRIPT {"name": } END')


@pytest.mark.parametrize("kept", [20, 90, 200])
def test_a_script_that_a_program_cut_off_is_none(kept):
    task = Call("task", "child", prompt=SCRIPT.prompt)
    prompt = Script("parent", (Step(calls=(task,)),)).prompt

    assert find(prompt[:kept]) is None
    assert find(f"{prompt[:kept]}\n\nWrite a title for this.") is None


def test_the_text_is_what_the_model_says_step_by_step():
    progress, said = Progress(SCRIPT), ""

    first = progress.next()
    assert [call for _, call in first.calls] == [EFFECT]
    said += "".join(first.words)
    progress.said, progress.made["one"] = said, 1
    progress.finished(["tick 1\ndid one\n"])
    last = progress.next()
    said += "".join(last.words)

    assert not last.calls
    assert said == SCRIPT.text == "turn.0.0 turn.0.1 turn.1.0 turn.end "


def test_a_call_without_a_result_is_made_again_without_the_words():
    progress = Progress(SCRIPT, said="turn.0.0 turn.0.1 ")
    progress.made["one"] = 1

    answer = progress.next()

    assert answer.words == []
    assert [call_id for call_id, _ in answer.calls] == ["one_1"]


def test_a_call_that_never_succeeds_ends_the_turn_with_a_word_that_says_so():
    progress = Progress(SCRIPT, said="turn.0.0 turn.0.1 ")
    progress.made["one"] = 4

    assert progress.next().words == ["turn.stuck-at-one "]


def test_every_message_into_the_turn_is_heard_once():
    progress = Progress(Script("turn", ()), steers=["left", "right"])
    progress.said = "heard-left "

    assert progress.next().words == ["heard-right ", "turn.end "]


@pytest.mark.parametrize(
    "call_id", ["one-two_3", "call_1f+one-two_3", "call_+one-two_0"]
)
def test_the_name_of_a_call_survives_what_programs_put_before_it(call_id):
    assert key_of(call_id) == "one-two"

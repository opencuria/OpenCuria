"""Tests for the stand-in of OpenAI."""

import json

import pytest

from live_update.model import responses
from live_update.model.script import Call, Script, Step

EFFECT = Call("effect", "one", "/workspace/go")
SCRIPT = Script("turn", (Step(words=1, calls=(EFFECT,)),))
TOOLS = [{"type": "function", "name": "exec_command"}]


def message(role, text):
    return {"type": "message", "role": role, "content": [{"text": text}]}


def call(call_id, name="exec_command"):
    return {"type": "function_call", "call_id": call_id, "name": name}


def output(call_id, text):
    return {"type": "function_call_output", "call_id": call_id, "output": text}


PROMPT = message("user", SCRIPT.prompt)
BEGUN = (PROMPT, message("assistant", "turn.0.0 "), call("call_+one_0"))
RUNNING = output("call_+one_0", "tick 1\nProcess running with session ID 7\n")


def ask(*items, tools=TOOLS):
    return responses.answer({"input": list(items), "tools": tools})


def test_a_command_is_asked_for_news_until_it_ends():
    ((first, tool, arguments),) = ask(PROMPT).calls
    assert (first, tool) == ("call_+one_0", "exec_command")
    assert arguments["cmd"] == "effect one /workspace/go"

    ((news, tool, arguments),) = ask(*BEGUN, RUNNING).calls
    assert tool == "write_stdin"
    assert (arguments["session_id"], arguments["chars"]) == (7, "")

    polled = (
        call(news, "write_stdin"),
        output(news, "tick 9\nrunning with session ID 7"),
    )
    ((again, tool, _),) = ask(*BEGUN, RUNNING, *polled).calls
    assert tool == "write_stdin"
    assert again != news

    ended = ask(
        *BEGUN, RUNNING, *polled, call(again, "write_stdin"), output(again, "did one")
    )
    assert ended.answer.words == ["turn.end "]


def test_after_a_move_the_note_says_what_became_of_a_command():
    note = "<opencuria_continuation>The command ended:\n{}</opencuria_continuation>"

    done = ask(*BEGUN, RUNNING, message("user", note.format("did one")))
    lost = ask(*BEGUN, RUNNING, message("user", note.format("nothing")))

    assert done.answer.words == ["turn.end "]
    assert [tool for _, tool, _ in lost.calls] == ["exec_command"]


def test_a_message_into_the_turn_is_heard():
    steered = (*BEGUN, output("call_+one_0", "did one"), message("user", "STEER left"))

    assert ask(*steered).answer.words == ["heard-left ", "turn.end "]


def test_a_question_that_was_cut_off_is_asked_again():
    question = Script("turn", (Step(words=0, calls=(Call("question", "one"),)),))
    asked = (message("user", question.prompt), call("call_+one_0", "question"))

    again = ask(*asked, output("call_+one_0", "aborted by user"))
    answered = ask(*asked, output("call_+one_0", "Yes"))

    assert [tool for _, tool, _ in again.calls] == ["question"]
    assert answered.answer.words == ["turn.end "]


def test_a_request_without_tools_or_script_is_an_aside():
    assert ask(PROMPT, tools=[]).answer.name == "aside"
    assert ask(message("user", "Hello")).answer.name == "aside"


def test_it_has_no_tool_for_what_nobody_asks_codex():
    task = Script("turn", (Step(calls=(Call("task", "one"),)),))

    with pytest.raises(ValueError, match="no stand-in for task"):
        ask(message("user", task.prompt))


def test_the_stream_ends_with_everything_that_was_said():
    whole = b"".join(data for _, data in responses.stream(ask(PROMPT))).decode()
    seen = [json.loads(line[6:]) for line in whole.splitlines() if line[:6] == "data: "]

    assert seen[0]["type"] == "response.created"
    assert seen[-1]["type"] == "response.completed"
    words, called = seen[-1]["response"]["output"]
    assert words["content"][0]["text"] == "turn.0.0 "
    assert called["call_id"] == "call_+one_0"


def test_the_catalog_gives_codex_its_commands():
    (model,) = responses.catalog(["stand-in/codex"])

    assert model["slug"] == "~stand-in/codex"
    assert model["shell_type"] == "unified_exec"

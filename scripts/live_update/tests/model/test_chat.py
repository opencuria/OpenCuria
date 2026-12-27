"""Tests for the stand-in of OpenRouter."""

import json

from live_update.model import chat
from live_update.model.script import Call, Script, Step

EFFECT = Call("effect", "one", "/workspace/go")
SCRIPT = Script("turn", (Step(words=1, calls=(EFFECT,)),))
TOOLS = [{"type": "function"}]


def user(text):
    return {"role": "user", "content": text}


def assistant(text, *call_ids):
    calls = [{"id": call_id, "function": {}} for call_id in call_ids]
    return {"role": "assistant", "content": text, "tool_calls": calls}


def result(call_id, text):
    return {"role": "tool", "tool_call_id": call_id, "content": text}


def ask(*messages, tools=TOOLS):
    return chat.answer({"messages": list(messages), "tools": tools})


def events(answer):
    whole = b"".join(data for _, data in chat.stream(answer)).decode()
    lines = [line.removeprefix("data: ") for line in whole.split("\n\n") if line]
    assert lines.pop() == "[DONE]"
    return [json.loads(line) for line in lines]


def test_a_turn_goes_on_with_what_the_conversation_does_not_have():
    call = assistant("turn.0.0 ", "one_0")

    first = ask(user(SCRIPT.prompt))
    waiting = ask(
        user(SCRIPT.prompt), call, result("one_0", "The command was interrupted")
    )
    last = ask(user(SCRIPT.prompt), call, result("one_0", "tick 1\ndid one"))

    assert (first.words, [i for i, _ in first.calls]) == (["turn.0.0 "], ["one_0"])
    assert (waiting.words, [i for i, _ in waiting.calls]) == ([], ["one_1"])
    assert (last.words, last.calls) == (["turn.end "], [])


def test_a_new_script_starts_over_and_a_message_without_one_steers():
    later = Script("later", ())
    before = (user(SCRIPT.prompt), assistant("turn.0.0 ", "one_0"))
    done = result("one_0", "did one")

    assert ask(*before, user(later.prompt)).words == ["later.end "]
    steered = ask(*before, done, user([{"type": "text", "text": "STEER left"}]))
    assert steered.words == ["heard-left ", "turn.end "]


def test_a_permission_that_was_answered_counts_whatever_the_result_says():
    write = Call("write", "file", "/workspace/a")
    script = Script("turn", (Step(words=0, calls=(write,)),))

    answer = ask(
        user(script.prompt), assistant("", "file_0"), result("file_0", "Wrote")
    )

    assert answer.words == ["turn.end "]


def test_without_tools_or_script_it_is_asked_for_a_title():
    assert ask(user(SCRIPT.prompt), tools=[]).name == "aside"
    assert ask(user("What is this?")).name == "aside"


def test_the_stream_holds_the_words_and_the_call():
    *spoken, called, end = events(ask(user(SCRIPT.prompt)))

    assert [s["choices"][0]["delta"]["content"] for s in spoken] == ["turn.0.0 "]
    function = called["choices"][0]["delta"]["tool_calls"][0]
    assert function["id"] == "one_0"
    assert json.loads(function["function"]["arguments"])["command"] == (
        "effect one /workspace/go"
    )
    assert end["choices"][0]["finish_reason"] == "tool_calls"


def test_each_kind_of_call_has_a_tool():
    kinds = ("question", "write", "task")
    calls = tuple(Call(kind, kind, "/workspace/a", "Go") for kind in kinds)

    answer = ask(user(Script("turn", (Step(words=0, calls=calls),)).prompt))

    names = [
        event["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
        for event in events(answer)[:-1]
    ]
    assert names == list(kinds)


def test_the_catalog_lists_models_with_tools():
    (model,) = chat.catalog(["stand-in/native"])

    assert model["id"] == "stand-in/native"
    assert model["supported_parameters"] == ["tools", "reasoning"]

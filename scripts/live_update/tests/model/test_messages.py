"""Tests for the stand-in of Anthropic."""

import json

from live_update.model import messages
from live_update.model.script import Call, Script, Step

EFFECT = Call("effect", "one")
SCRIPT = Script("turn", (Step(words=1, calls=(EFFECT,)),))


def user(*content):
    return {"role": "user", "content": list(content)}


def text(words):
    return {"type": "text", "text": words}


def result(call_id, words, **more):
    return {"type": "tool_result", "tool_use_id": call_id, "content": words, **more}


CALLED = {
    "role": "assistant",
    "content": [text("turn.0.0 "), {"type": "tool_use", "id": "one_0", "name": "Bash"}],
}


def ask(*conversation, tools=("Bash",)):
    return messages.answer({"messages": list(conversation), "tools": list(tools)})


def events(answer):
    whole = b"".join(data for _, data in messages.stream(answer)).decode()
    return [json.loads(line[6:]) for line in whole.splitlines() if line[:6] == "data: "]


def test_a_turn_ends_once_its_command_said_so():
    prompt = {"role": "user", "content": SCRIPT.prompt}

    assert ask(prompt).words == ["turn.0.0 "]
    assert [i for i, _ in ask(prompt, CALLED).calls] == ["one_1"]
    done = ask(prompt, CALLED, user(result("one_0", [text("did one")])))
    assert (done.words, done.calls) == (["turn.end "], [])


def test_a_call_the_program_put_off_is_made_again():
    question = Call("question", "one")
    script = Script("turn", (Step(words=0, calls=(question,)),))
    called = {"role": "assistant", "content": CALLED["content"][1:]}
    put_off = result("one_0", "PreToolUse: hook deferred this call", is_error=True)

    again = ask(user(text(script.prompt)), called, user(put_off))
    answered = ask(user(text(script.prompt)), called, user(result("one_0", "Yes")))

    assert [i for i, _ in again.calls] == ["one_1"]
    assert answered.words == ["turn.end "]


def test_a_message_beside_a_result_steers():
    prompt = user(text(SCRIPT.prompt))
    steered = user(result("one_0", "did one"), text("The user says: STEER left"))

    assert ask(prompt, CALLED, steered).words == ["heard-left ", "turn.end "]


def test_a_request_without_tools_or_script_is_an_aside():
    assert ask(user(text(SCRIPT.prompt)), tools=()).name == "aside"
    assert ask(user(text("quota"))).name == "aside"


def test_the_stream_has_a_block_for_the_words_and_one_for_every_call():
    seen = events(ask(user(text(SCRIPT.prompt))))

    assert seen[0]["type"] == "message_start"
    assert seen[-1]["type"] == "message_stop"
    starts = [e for e in seen if e["type"] == "content_block_start"]
    assert [(e["index"], e["content_block"]["type"]) for e in starts] == [
        (0, "text"),
        (1, "tool_use"),
    ]
    (arguments,) = [
        e["delta"]["partial_json"]
        for e in seen
        if e["type"] == "content_block_delta" and "partial_json" in e["delta"]
    ]
    assert json.loads(arguments)["command"] == "effect one"
    (end,) = [e for e in seen if e["type"] == "message_delta"]
    assert end["delta"]["stop_reason"] == "tool_use"


def test_each_kind_of_call_has_a_tool():
    kinds = ("question", "write", "task")
    calls = tuple(Call(kind, kind, "/workspace/a", "Go") for kind in kinds)

    seen = events(ask(user(text(Script("turn", (Step(0, calls=calls),)).prompt))))

    starts = [e["content_block"] for e in seen if e["type"] == "content_block_start"]
    assert [block["name"] for block in starts] == [
        "mcp__opencuria__question",
        "Write",
        "Agent",
    ]

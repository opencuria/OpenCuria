"""Chat completions as OpenRouter serves them: the native engine."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from typing import cast

from live_update.model.script import (
    ASIDE,
    STEER,
    Answer,
    Call,
    Piece,
    Progress,
    find,
    key_of,
)

Json = Mapping[str, object]

#: Seconds a command may take: longer than any update.
_LIMIT = 1200


def text_of(content: object) -> str:
    """Return the text of a message, which may come in pieces."""
    if isinstance(content, str):
        return content
    pieces = cast("Sequence[object]", content or [])
    texts = [cast("Json", piece).get("text") for piece in pieces if piece]
    return "\n".join(str(text) for text in texts if text)


def progress(messages: Sequence[Json]) -> Progress | None:
    """Read how far the last script of a conversation has come, None without one."""
    turn: Progress | None = None
    for message in messages:
        text = text_of(message.get("content"))
        if message["role"] == "user" and (script := find(text)):
            turn = Progress(script)
        elif turn is None:
            continue
        elif message["role"] == "user":
            turn.steers += STEER.findall(text)
        elif message["role"] == "assistant":
            turn.said += text
            calls = cast("Sequence[Json]", message.get("tool_calls") or [])
            turn.made.update(key_of(str(call["id"])) for call in calls)
        elif message["role"] == "tool":
            key = key_of(str(message["tool_call_id"]))
            effects = {c.key for s in turn.script.steps for c in s.calls if _runs(c)}
            turn.finished([text] if key in effects else [f"did {key}"])
    return turn


def _runs(call: Call) -> bool:
    return call.kind == "effect"


def _call(call: Call) -> tuple[str, dict[str, object]]:
    """Return the tool of the native engine for *call*, and its arguments."""
    match call.kind:
        case "effect":
            command = f"effect {call.key} {call.path}".strip()
            return "bash", {"command": command, "timeout": _LIMIT}
        case "question":
            return "question", {"questions": [{"question": f"{call.key}?"}]}
        case "write":
            return "write", {"path": call.path, "content": f"{call.key}\n"}
        case "task":
            return "task", {"description": call.key, "prompt": call.prompt}


def _chunk(delta: Json) -> bytes:
    return _data({"choices": [{"delta": delta}]})


def _data(document: Json) -> bytes:
    return f"data: {json.dumps(document)}\n\n".encode()


def stream(answer: Answer) -> Iterator[Piece]:
    """Yield *answer* as the events of a completion, at the speed it is spoken."""
    for word in answer.words:
        yield answer.pause, _chunk({"content": word})
    for index, (call_id, call) in enumerate(answer.calls):
        name, arguments = _call(call)
        function = {"name": name, "arguments": json.dumps(arguments)}
        made = {"index": index, "id": call_id, "type": "function", "function": function}
        yield 0, _chunk({"tool_calls": [made]})
    reason = "tool_calls" if answer.calls else "stop"
    usage = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
    nothing: Json = {}
    last = {"choices": [{"delta": nothing, "finish_reason": reason}], "usage": usage}
    yield 0, _data(last) + b"data: [DONE]\n\n"


def answer(body: Json) -> Answer:
    """Return what the model says to a request; without tools it is asked for a title."""
    turn = progress(cast("Sequence[Json]", body["messages"]))
    return turn.next() if turn and body.get("tools") else ASIDE


def catalog(names: Sequence[str]) -> list[dict[str, object]]:
    """Return *names* as OpenRouter lists its models."""
    return [
        {
            "id": name,
            "name": name,
            "context_length": 1_000_000,
            "supported_parameters": ["tools", "reasoning"],
        }
        for name in names
    ]

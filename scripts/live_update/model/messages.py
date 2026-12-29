"""The Messages API of Anthropic: the Claude CLI in the virtual machine."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator, Mapping, Sequence
from typing import cast

from live_update.model.chat import text_of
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

#: Milliseconds, the most the CLI allows a command.
_LIMIT = 600_000
#: What the CLI answers for a call it did not make because another one waits.
_PUT_OFF = "hook deferred this call"


def _blocks(message: Json, kind: str) -> list[Json]:
    content = message["content"]
    if isinstance(content, str):
        return []
    blocks = cast("Sequence[Json]", content)
    return [block for block in blocks if block.get("type") == kind]


def progress(messages: Sequence[Json]) -> Progress | None:
    """Read how far the last script of a conversation has come, None without one."""
    turn: Progress | None = None
    for message in messages:
        text = text_of(message["content"])
        if message["role"] == "assistant":
            if turn:
                turn.said += text
                calls = _blocks(message, "tool_use")
                turn.made.update(key_of(str(call["id"])) for call in calls)
            continue
        if script := find(text):
            turn = Progress(script)
        elif turn:
            turn.steers += STEER.findall(text)
        for result in _blocks(message, "tool_result") if turn else ():
            _heed(cast("Progress", turn), result)
    return turn


def _heed(turn: Progress, result: Json) -> None:
    text, key = text_of(result.get("content")), key_of(str(result["tool_use_id"]))
    kinds = {call.key: call.kind for step in turn.script.steps for call in step.calls}
    if kinds.get(key) == "effect":
        turn.finished([text])
    elif not (result.get("is_error") and _PUT_OFF in text):
        turn.finished([f"did {key}"])


def _call(call: Call) -> tuple[str, dict[str, object]]:
    """Return the tool of the CLI for *call*, and its arguments."""
    match call.kind:
        case "effect":
            command = f"effect {call.key} {call.path}".strip()
            about = {"description": call.key, "timeout": _LIMIT}
            return "Bash", {"command": command, **about}
        case "question":
            questions = [{"question": f"{call.key}?"}]
            return "mcp__opencuria__question", {"questions": questions}
        case "write":
            return "Write", {"file_path": call.path, "content": f"{call.key}\n"}
        case "task":
            about = {"description": call.key, "subagent_type": "general"}
            return "Agent", {**about, "prompt": call.prompt}


def _event(kind: str, **fields: object) -> bytes:
    data = json.dumps({"type": kind, **fields})
    return f"event: {kind}\ndata: {data}\n\n".encode()


def stream(answer: Answer) -> Iterator[Piece]:
    """Yield *answer* as the events of a message, at the speed it is spoken."""
    message: Json = {
        "id": f"msg_{uuid.uuid4().hex}",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-4-5",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 0},
    }
    yield 0, _event("message_start", message=message)
    index = 0
    if answer.words:
        block: dict[str, object] = {"type": "text", "text": ""}
        yield 0, _event("content_block_start", index=index, content_block=block)
        for word in answer.words:
            delta = {"type": "text_delta", "text": word}
            yield answer.pause, _event("content_block_delta", index=index, delta=delta)
        yield 0, _event("content_block_stop", index=index)
        index += 1
    for call_id, call in answer.calls:
        name, arguments = _call(call)
        block = {"type": "tool_use", "id": call_id, "name": name, "input": {}}
        yield 0, _event("content_block_start", index=index, content_block=block)
        delta = {"type": "input_json_delta", "partial_json": json.dumps(arguments)}
        yield 0, _event("content_block_delta", index=index, delta=delta)
        yield 0, _event("content_block_stop", index=index)
        index += 1
    reason = "tool_use" if answer.calls else "end_turn"
    ended = {"stop_reason": reason, "stop_sequence": None}
    yield 0, _event("message_delta", delta=ended, usage={"output_tokens": 10})
    yield 0, _event("message_stop")


def answer(body: Json) -> Answer:
    """Return what the model says to a request; without tools the CLI only looks."""
    turn = progress(cast("Sequence[Json]", body["messages"]))
    return turn.next() if turn and body.get("tools") else ASIDE

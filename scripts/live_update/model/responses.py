"""The Responses API of OpenAI: the Codex app server in the virtual machine."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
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

#: What OpenCuria tells the model of a turn that moved to another worker.
_NOTE = "<opencuria_continuation>"
_RUNNING = re.compile(r"running with session ID (\d+)")
#: Milliseconds until Codex hands back a command that still runs.
_PATIENCE = 20_000


@dataclass
class _Turn:
    """A turn and the commands of it that run on in the background."""

    progress: Progress
    #: The session of each running command.
    sessions: dict[str, int] = field(default_factory=dict[str, int])


def _read(items: Sequence[Json]) -> _Turn | None:
    """Read how far the last script of a conversation has come, None without one."""
    turn: _Turn | None = None
    for item in items:
        text = text_of(item.get("content"))
        if item.get("role") == "user" and (script := find(text)):
            turn = _Turn(Progress(script))
        elif turn:
            _go_on(turn, item, text)
    return turn


def _go_on(turn: _Turn, item: Json, text: str) -> None:
    match item.get("type"):
        case "message" if item["role"] == "assistant":
            turn.progress.said += text
        case "message" if text.startswith(_NOTE):
            turn.progress.finished([text])
            turn.sessions.clear()
        case "message":
            turn.progress.steers += STEER.findall(text)
        case "function_call" if item["name"] != "write_stdin":
            turn.progress.made[key_of(str(item["call_id"]))] += 1
        case "function_call_output":
            _heed(turn, key_of(str(item["call_id"])), text_of(item["output"]))
        case _:
            pass


def _heed(turn: _Turn, key: str, text: str) -> None:
    calls = {c.key: c.kind for step in turn.progress.script.steps for c in step.calls}
    turn.sessions.pop(key, None)
    if calls.get(key) != "effect":
        if "aborted" not in text:
            turn.progress.finished([f"did {key}"])
        return
    turn.progress.finished([text])
    if running := _RUNNING.search(text):
        turn.sessions[key] = int(running[1])


def _call(turn: _Turn | None, call: Call) -> tuple[str, dict[str, object]]:
    """Return the tool of Codex for *call*, and its arguments."""
    if turn and call.key in turn.sessions:
        session = {"session_id": turn.sessions[call.key], "chars": ""}
        return "write_stdin", {**session, "yield_time_ms": _PATIENCE}
    if call.kind == "effect":
        command = f"effect {call.key} {call.path}".strip()
        return "exec_command", {"cmd": command, "yield_time_ms": _PATIENCE}
    if call.kind == "question":
        return "question", {"questions": [{"question": f"{call.key}?"}]}
    raise ValueError(f"Codex has no stand-in for {call.kind}")


def _event(kind: str, **fields: object) -> bytes:
    data = json.dumps({"type": kind, **fields})
    return f"event: {kind}\ndata: {data}\n\n".encode()


@dataclass(frozen=True)
class Reply:
    """An answer in the words of Codex: the text, and each call with its tool."""

    answer: Answer
    calls: list[tuple[str, str, dict[str, object]]]


def stream(reply: Reply) -> Iterator[Piece]:
    """Yield *reply* as the events of a response, at the speed it is spoken."""
    name = uuid.uuid4().hex
    started: Json = {"id": f"resp_{name}", "status": "in_progress", "output": []}
    yield 0, _event("response.created", response=started)
    output: list[dict[str, object]] = []
    if words := reply.answer.words:
        said: Json = {"type": "output_text", "text": "".join(words), "annotations": []}
        message = {"id": f"msg_{name}", "type": "message", "role": "assistant"}
        empty: Json = {**message, "status": "in_progress", "content": []}
        yield 0, _event("response.output_item.added", output_index=0, item=empty)
        place = {"item_id": f"msg_{name}", "output_index": 0, "content_index": 0}
        for word in words:
            yield (
                reply.answer.pause,
                _event("response.output_text.delta", **place, delta=word),
            )
        output.append({**message, "status": "completed", "content": [said]})
        yield 0, _event("response.output_item.done", output_index=0, item=output[0])
    for call_id, tool, arguments in reply.calls:
        item: dict[str, object] = {
            "id": f"fc_{uuid.uuid4().hex}",
            "type": "function_call",
            "call_id": call_id,
            "name": tool,
            "arguments": json.dumps(arguments),
        }
        at = len(output)
        output.append(item)
        yield 0, _event("response.output_item.added", output_index=at, item=item)
        yield 0, _event("response.output_item.done", output_index=at, item=item)
    usage = {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}
    ended = {"id": f"resp_{name}", "status": "completed", "output": output}
    yield 0, _event("response.completed", response={**ended, "usage": usage})


def answer(body: Json) -> Reply:
    """Return what the model says to a request; without a script it is an aside."""
    turn = _read(cast("Sequence[Json]", body["input"]))
    if turn is None or not body.get("tools"):
        return Reply(ASIDE, [])
    what = turn.progress.next()
    calls: list[tuple[str, str, dict[str, object]]] = []
    for call_id, call in what.calls:
        tool, arguments = _call(turn, call)
        # A command is asked for news as often as it takes, each time by a new id.
        news = f"{uuid.uuid4().hex[:8]}+" if tool == "write_stdin" else ""
        calls.append((f"call_{news or '+'}{call_id}", tool, arguments))
    return Reply(what, calls)


def catalog(names: Sequence[str]) -> list[dict[str, object]]:
    """Return what the app server wants to know of the models *names*."""
    return [
        {
            "slug": f"~{name}",
            "display_name": name,
            "description": "Stand-in",
            "base_instructions": "Use tools to complete the task.",
            "default_reasoning_level": "low",
            "supported_reasoning_levels": [],
            "shell_type": "unified_exec",
            "tool_mode": "direct",
            "apply_patch_tool_type": "freeform",
            "visibility": "list",
            "supported_in_api": True,
            "priority": 0,
            "supports_reasoning_summaries": False,
            "support_verbosity": False,
            "truncation_policy": {"mode": "tokens", "limit": 10000},
            "supports_parallel_tool_calls": True,
            "context_window": 1_000_000,
            "experimental_supported_tools": [],
            "input_modalities": ["text", "image"],
        }
        for name in names
    ]

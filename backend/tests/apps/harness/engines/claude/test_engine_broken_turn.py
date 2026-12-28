"""Messages after a turn that broke off: its worker was killed, or the CLI failed."""

from __future__ import annotations

import asyncio
import json
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest

from apps.harness.engines.claude import engine as claude_engine
from apps.harness.engines.shared.retelling import BROKE_OFF, UNANSWERED
from apps.harness.engines.shared.session import SessionBinding, SessionRefusedError
from apps.harness.providers.base import LLMMessage
from tests.apps.harness.engines.claude.handover_fixtures import (
    Call,
    MovingTurn,
    ScriptedModel,
    said,
)
from tests.apps.harness.support.helpers import poll_until

#: A command whose worker dies when half of it is done.
CUT_OFF: Call = ("Bash", {"command": "echo half >> effects; sleep 20"})
#: What the chat holds of the turn that broke off.
CHAT = [
    LLMMessage(role="user", content="Do the work."),
    LLMMessage(
        role="assistant",
        content="I begin.",
        tool_calls=[
            {"id": "call-1-0", "name": "bash", "arguments": json.dumps(CUT_OFF[1])}
        ],
    ),
    LLMMessage(role="tool", content="", tool_call_id="call-1-0"),
]


def _turn(tmp_path: Path, *messages: list[Call]) -> MovingTurn:
    return MovingTurn(tmp_path, ScriptedModel(list(messages)))


async def _lose_worker(turn: MovingTurn) -> None:
    """Kill the worker of a turn and its CLI while a command runs."""
    turn.model = ScriptedModel([[CUT_OFF]], name="lost")
    await turn.lose_worker(
        lambda: turn.effects == ["half"] and "echo half" in turn.recorded,
        prompt="Do the work.",
    )
    assert turn.binding.open
    turn.model = ScriptedModel([])


async def _request(turn: MovingTurn, **options: Any) -> dict[str, Any]:
    """Send a message that is answered; return what the model was asked."""
    run = await turn.work(**options)
    assert (run.result.output, run.result.finish_reason) == ("fixture answer", "stop")
    (asked,) = [item for item in run.requests if item.get("tools")]
    return asked


@pytest.mark.parametrize("turns_before", [0, 1])
@pytest.mark.parametrize("torn", [False, True])
async def test_the_next_message_after_a_crash_goes_on_in_the_session(
    tmp_path, turns_before, torn
):
    """The CLI kept what it wrote down; the model learns that this may not be all."""
    turn = _turn(tmp_path)
    for _ in range(turns_before):
        await turn.work(prompt="Hello.")
    await _lose_worker(turn)
    session = turn.binding.id
    if torn:
        with turn.transcript.open("a") as transcript:
            transcript.write('{"parentUuid":"0b5fd1c2","type":"assis')

    asked = await _request(turn, prompt="Go on.", history=CHAT)
    assert turn.binding == SessionBinding(session)
    recorded = json.dumps(asked["messages"])
    assert ("Hello." in recorded) is bool(turns_before)
    assert "echo half" in recorded
    text = said(asked)
    told = ["Do the work.", BROKE_OFF, UNANSWERED, "Go on."]
    assert [text.count(part) for part in told] == [1] * len(told)
    assert sorted(told, key=text.index) == told

    asked = await _request(turn, prompt="And more.")
    assert turn.binding == SessionBinding(session)
    assert BROKE_OFF not in said(asked), "that turn ended in order"
    assert "Go on." in json.dumps(asked["messages"])
    assert turn.effects == ["half"], "nothing is carried out again"


async def test_a_message_the_session_never_got_is_told_again(tmp_path):
    """The CLI may be killed before it writes down what the user said."""
    turn = _turn(tmp_path)
    await turn.work(prompt="Hello.")
    session, known = turn.binding, turn.transcript.read_text()
    await _lose_worker(turn)
    turn.transcript.write_text(known)
    asked = await _request(turn, prompt="Go on.", history=CHAT)
    assert turn.binding == session
    assert "Hello." in json.dumps(asked["messages"])
    assert "echo half" not in json.dumps(asked["messages"])
    told = ["Do the work.", BROKE_OFF, UNANSWERED, "Go on."]
    assert all(part in said(asked) for part in told)


async def test_a_message_that_begins_nothing_keeps_what_the_model_must_know(
    tmp_path, monkeypatch
):
    """The message after it is told, too, that a turn broke off."""
    turn = _turn(tmp_path)
    await _lose_worker(turn)
    before = turn.states[-1]

    async def away(*_args: object) -> str:
        raise ConnectionError("The runner is away")

    monkeypatch.setattr(claude_engine.ClaudeEngine, "_ensure_cli", away)
    with pytest.raises(ConnectionError):
        await turn.work(prompt="Go on.", history=CHAT)
    assert turn.states[-1] == before
    monkeypatch.undo()
    assert BROKE_OFF in said(await _request(turn, prompt="Go on now.", history=CHAT))
    assert not turn.binding.open


async def test_a_turn_the_user_stopped_ended_in_order(tmp_path):
    """The CLI writes down that it was interrupted; the model needs no more."""
    turn = _turn(tmp_path, [CUT_OFF])
    running = asyncio.create_task(turn.work(prompt="Do the work."))
    await poll_until(lambda: turn.effects == ["half"], within=30)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    stopped = turn.binding
    assert not stopped.open
    turn.model = ScriptedModel([])
    asked = await _request(turn, prompt="Go on.")
    assert turn.binding == stopped
    assert BROKE_OFF not in said(asked)
    assert "interrupted by user" in json.dumps(asked["messages"])


async def test_a_session_the_cli_refuses_blocks_the_chat_only_once(tmp_path):
    turn = _turn(tmp_path)
    await turn.work(prompt="Hello.")
    lost, asked = turn.binding.id, turn.requests
    turn.transcript.write_text('{"type":"user","message":')
    with pytest.raises(SessionRefusedError, match="Claude Code could not open"):
        await turn.work(prompt="Go on.")
    assert turn.binding == SessionBinding()
    assert turn.requests == asked, "nothing was done"
    text = said(await _request(turn, prompt="Go on.", history=CHAT[:2]))
    assert turn.binding.id not in {"", lost}
    assert "Do the work." in text, "the new session is told of the chat"


@pytest.mark.parametrize("lost_with", ["reset", "crash"])
async def test_a_chat_goes_on_without_what_its_session_knew(tmp_path, lost_with):
    """A reset removes the transcript; a crash may come before the CLI wrote one."""
    turn = _turn(tmp_path)
    await _lose_worker(turn)
    lost = turn.binding.id
    if lost_with == "reset":
        shutil.rmtree(turn.folder)
    else:
        lines = turn.transcript.read_text().splitlines(keepends=True)
        said_at = next(at for at, line in enumerate(lines) if "Do the work." in line)
        turn.transcript.write_text("".join(lines[:said_at]))
    text = said(await _request(turn, prompt="Go on.", history=CHAT))
    assert turn.binding.id not in {"", lost}
    assert all(part in text for part in ("Do the work.", "echo half", BROKE_OFF))


async def test_a_session_may_grow_without_a_limit(tmp_path):
    """Its transcript never passes through OpenCuria."""
    turn = _turn(tmp_path)
    await turn.work(prompt="Hello.")
    session, transcript = turn.binding, turn.transcript
    begun = transcript.read_text()
    first = json.loads(next(line for line in begun.splitlines() if "Hello." in line))
    # What a session holds of the time before its context was last summed up.
    earlier = {**first, "message": {"role": "user", "content": "x" * 1_000_000}}
    with transcript.open("w") as file:
        for _ in range(80):
            file.write(json.dumps({**earlier, "uuid": str(uuid.uuid4())}) + "\n")
        file.write(begun)
    asked = await _request(turn, prompt="Go on.")
    assert turn.binding == session
    assert "Hello." in json.dumps(asked["messages"])


async def test_a_session_from_before_1_0_goes_on_where_it_was(tmp_path):
    """LEGACY(engine-session-copies): each resume had a folder of its own."""
    turn = _turn(tmp_path)
    await turn.work(prompt="Hello.")
    session, home = turn.binding, turn.folder / "config"
    old = home / "resume-0f3a9c1d2b4e5f60"
    old.mkdir()
    shutil.move(home / "projects", old / "projects")
    asked = await _request(turn, prompt="Go on.")
    assert "Hello." in json.dumps(asked["messages"])
    assert turn.binding == session
    assert not (home / "projects").exists()
    (transcript,) = old.glob(f"projects/*/{session.id}.jsonl")
    assert "Go on." in transcript.read_text()

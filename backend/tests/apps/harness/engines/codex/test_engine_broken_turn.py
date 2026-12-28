"""Messages after a turn that broke off: its worker was killed, or Codex failed."""

from __future__ import annotations

import json
import shutil
import uuid
from typing import Any

import pytest

from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.handover import HandoverFailedError
from apps.harness.engines.codex.carry import CodexState, pack_turn
from apps.harness.engines.codex.errors import NOT_BEGUN, CodexRecoveryError
from apps.harness.engines.codex.protocol import CodexProtocol, CodexRPCError
from apps.harness.engines.codex.turn import CodexSession
from apps.harness.engines.shared.retelling import BROKE_OFF, UNANSWERED
from apps.harness.engines.shared.session import SessionBinding, SessionRefusedError
from apps.harness.providers.base import LLMMessage, Usage
from apps.harness.tools.base import ToolRegistry
from tests.apps.harness.engines.codex.codex_fixtures import (
    LocalAccessor,
    auth,
    codex_engine,
)
from tests.apps.harness.engines.codex.handover_fixtures import (
    Call,
    MovingTurn,
    ScriptedModel,
)

#: A command whose worker dies when half of it is done.
CUT_OFF: Call = ("exec_command", {"cmd": "echo half >> effects; sleep 60"})
#: What the chat holds of the turn that broke off.
CHAT = [
    LLMMessage(role="user", content="Do the work."),
    LLMMessage(
        role="assistant",
        content="I begin.",
        tool_calls=[
            {"id": "call_1", "name": "bash", "arguments": json.dumps(CUT_OFF[1])}
        ],
    ),
    LLMMessage(role="tool", content="", tool_call_id="call_1"),
]


def _said(request: dict[str, Any]) -> str:
    """Return the message of the user a request of the model ends with."""
    last = request["input"][-1]
    assert (last["type"], last["role"]) == ("message", "user")
    return "".join(part["text"] for part in last["content"])


def _refuse(monkeypatch: pytest.MonkeyPatch, refused: str) -> None:
    """Let Codex refuse every *refused* request."""
    request = CodexProtocol.request

    async def refuse(rpc: CodexProtocol, method: str, params: Any, **more: Any) -> Any:
        if method == refused:
            raise CodexRPCError(method, -32600)
        return await request(rpc, method, params, **more)

    monkeypatch.setattr(CodexProtocol, "request", refuse)


async def _lose_worker(turn: MovingTurn, model: ScriptedModel) -> None:
    """Kill the worker of a turn and its Codex while a command runs."""
    model.rounds = [["I begin.", CUT_OFF]]
    await turn.lose_worker(
        lambda: turn.effects == ["half"] and "echo half" in turn.recorded,
        prompt="Do the work.",
    )
    assert turn.binding.open


@pytest.mark.parametrize("turns_before", [0, 1])
@pytest.mark.parametrize("torn", [False, True])
async def test_the_next_message_after_a_crash_goes_on_in_the_thread(
    tmp_path, turns_before, torn
):
    """Codex kept what it wrote down; the model learns that this may not be all."""
    model = ScriptedModel([])
    async with MovingTurn(tmp_path, model) as turn:
        for _ in range(turns_before):
            await turn.work(prompt="Hello.")
        await _lose_worker(turn, model)
        thread = turn.binding.id
        if torn:
            with turn.record.open("a") as record:
                record.write('{"timestamp":"2026-12-28T05:00:00.000Z","type":"respo')

        work = await turn.work(prompt="Go on.", history=CHAT)
        assert (work.result.output, work.result.finish_reason) == ("Done.", "stop")
        assert turn.binding == SessionBinding(thread)
        assert work.result.usage.total_tokens == 15, "only what this turn used"

        asked = len(model.requests)
        assert (await turn.work(prompt="And more.")).result.output == "Done."
        assert turn.binding == SessionBinding(thread)
    request = model.requests[asked - 1]
    recorded = json.dumps(request["input"][:-1])
    assert ("Hello." in recorded) is bool(turns_before)
    assert "I begin." in recorded
    assert "echo half" in recorded
    said = _said(request)
    told = ["Do the work.", BROKE_OFF, UNANSWERED, "Go on."]
    assert [said.count(text) for text in told] == [1] * len(told)
    assert sorted(told, key=said.index) == told
    assert "I begin." not in said, "the thread knows that"
    assert BROKE_OFF not in _said(model.requests[-1]), "that turn ended in order"
    assert "Go on." in json.dumps(model.requests[-1]["input"][:-1])
    assert turn.effects == ["half"], "the command ended with its worker"


async def test_a_message_the_thread_never_got_is_told_again(tmp_path):
    """Codex may be killed before it writes down what the user said."""
    model = ScriptedModel([])
    async with MovingTurn(tmp_path, model) as turn:
        await turn.work(prompt="Hello.")
        thread, known = turn.binding, turn.record.read_text()
        await _lose_worker(turn, model)
        turn.record.write_text(known)
        work = await turn.work(prompt="Go on.", history=CHAT)
        assert work.result.output == "Done."
        assert turn.binding == thread
    recorded = json.dumps(model.requests[-1]["input"][:-1])
    assert "Hello." in recorded
    assert "echo half" not in recorded
    told = ["Do the work.", BROKE_OFF, UNANSWERED, "Go on."]
    assert all(text in _said(model.requests[-1]) for text in told)


@pytest.mark.parametrize("failure", ["launch", "refusal"])
async def test_a_message_that_begins_nothing_keeps_what_the_model_must_know(
    tmp_path, monkeypatch, failure
):
    """The message after it is told, too, that a turn broke off."""
    model = ScriptedModel([])

    async def away(*_args: object) -> Any:
        raise ConnectionError("The runner is away")

    async with MovingTurn(tmp_path, model) as turn:
        await _lose_worker(turn, model)
        before = turn.state
        if failure == "launch":
            monkeypatch.setattr(turn.accessor, "ensure_runtime_artifact", away)
            expected = pytest.raises(ConnectionError)
        else:
            _refuse(monkeypatch, "turn/start")
            expected = pytest.raises(CodexRecoveryError, match=NOT_BEGUN)
        with expected:
            await turn.work(prompt="Go on.", history=CHAT)
        assert turn.state == before
        monkeypatch.undo()
        await turn.work(prompt="Go on now.", history=CHAT)
        assert not turn.binding.open
    assert BROKE_OFF in _said(model.requests[-1])


async def test_a_thread_codex_refuses_blocks_the_chat_only_once(tmp_path, monkeypatch):
    model = ScriptedModel([])
    async with MovingTurn(tmp_path, model) as turn:
        await turn.work(prompt="Hello.")
        lost, asked = turn.binding.id, len(model.requests)
        _refuse(monkeypatch, "thread/resume")
        with pytest.raises(SessionRefusedError, match="Codex could not open"):
            await turn.work(prompt="Go on.")
        assert turn.binding == SessionBinding()
        assert len(model.requests) == asked, "nothing was done"
        monkeypatch.undo()
        work = await turn.work(prompt="Go on.", history=CHAT[:2])
        assert work.result.output == "Done."
        assert turn.binding.id not in {"", lost}
    said = _said(model.requests[-1])
    assert "Do the work." in said, "the new thread is told of the chat"


@pytest.mark.parametrize("lost_with", ["reset", "crash"])
async def test_a_chat_goes_on_without_what_its_thread_knew(tmp_path, lost_with):
    """A reset removes the record; a crash may come before Codex wrote it.

    Codex refuses a message of more than a million characters.
    """
    model = ScriptedModel([])
    read = LLMMessage(
        role="assistant",
        tool_calls=[{"id": "read", "name": "read", "arguments": '{"path": "big"}'}],
    )
    result = LLMMessage(role="tool", content="x" * 50_000, tool_call_id="read")
    async with MovingTurn(tmp_path, model) as turn:
        await _lose_worker(turn, model)
        lost = turn.binding.id
        if lost_with == "reset":
            shutil.rmtree(turn.folder)
        else:
            begun = turn.record.read_text().splitlines(keepends=True)
            assert '"session_meta"' in begun[0]
            turn.record.write_text(begun[0])
        chat = [CHAT[0], *[read, result] * 30, *CHAT[1:]]
        work = await turn.work(prompt="Go on.", history=chat)
        assert work.result.output == "Done."
        assert turn.binding.id not in {"", lost}
    said = _said(model.requests[-1])
    assert all(text in said for text in ("Do the work.", "echo half", BROKE_OFF))


async def test_a_thread_may_grow_without_a_limit(tmp_path):
    """Neither its record nor what Codex says of it passes through OpenCuria."""
    model = ScriptedModel([])
    line = {
        "timestamp": "2026-12-28T05:00:00.000Z",
        "type": "event_msg",
        "payload": {"type": "agent_message", "message": "x" * 1_000_000},
    }
    async with MovingTurn(tmp_path, model) as turn:
        await turn.work(prompt="Hello.")
        thread = turn.binding
        begun = len(turn.record.read_text().splitlines())
        with turn.record.open("a") as record:
            for number in range(begun, begun + 80):
                record.write(json.dumps({**line, "ordinal": number}) + "\n")
        assert (await turn.work(prompt="Go on.")).result.output == "Done."
        assert turn.binding == thread
    assert "Hello." in json.dumps(model.requests[-1]["input"])


async def test_a_turn_of_another_worker_never_goes_on_without_its_thread(tmp_path):
    thread, accessor = str(uuid.uuid4()), LocalAccessor(tmp_path / "workspace")
    engine = codex_engine(
        ToolRegistry(),
        accessor,
        session=CodexSession(
            auth=auth("openrouter"),
            binding=SessionBinding(thread, open=True),
            engine_state={"provider_id": "openrouter"},
        ),
    )
    resume = pack_turn(CodexState(thread=thread, note="Go on.", usage=Usage()))
    options = RunOptions(session_id=str(uuid.uuid4()), resume=resume)
    with pytest.raises(HandoverFailedError, match="its session is gone"):
        await engine.run("", "build", "openrouter/test/model", "build", options)
    assert accessor.streams == []

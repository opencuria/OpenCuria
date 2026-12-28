"""Messages after a turn that broke off: its worker was killed, or Codex failed."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.handover import HandoverStateError
from apps.harness.engines.codex.carry import CodexState, pack_turn
from apps.harness.engines.codex.continuation import BROKE_OFF
from apps.harness.engines.codex.errors import NOT_BEGUN, CodexRecoveryError
from apps.harness.engines.codex.protocol import CodexProtocol, CodexRPCError
from apps.harness.engines.codex.turn import CodexSession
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


async def _lose_worker(turn: MovingTurn, model: ScriptedModel) -> None:
    """Kill the worker of a turn while its command runs."""
    model.rounds = [["I begin.", CUT_OFF]]
    await turn.lose_worker(lambda: turn.effects == ["half"], prompt="Do the work.")
    assert turn.state["codex_dirty"] is True


@pytest.mark.parametrize("turns_before", [0, 1])
async def test_the_next_message_after_a_killed_worker_begins_a_new_thread(
    tmp_path, turns_before
):
    """No thread is resumed that nobody checked; the chat tells the model all."""
    model = ScriptedModel([])
    async with MovingTurn(tmp_path, model) as turn:
        for _ in range(turns_before):
            await turn.work(prompt="Hello.")
        await _lose_worker(turn, model)
        lost = turn.thread

        work = await turn.work(prompt="Go on.", history=CHAT)
        assert (work.result.output, work.result.finish_reason) == ("Done.", "stop")
        assert turn.thread not in {"", lost}
        assert turn.state["codex_dirty"] is False
        assert work.result.usage.total_tokens == 15, "only what the new thread used"

        thread, asked = turn.thread, len(model.requests)
        assert (await turn.work(prompt="And more.")).result.output == "Done."
        assert turn.thread == thread, "the new thread goes on"
    request = model.requests[asked - 1]
    assert "function_call" not in {item["type"] for item in request["input"]}
    said = _said(request)
    told = ["Do the work.", "I begin.", "echo half", BROKE_OFF, "Go on."]
    assert [said.count(text) for text in told] == [1] * len(told)
    assert sorted(told, key=said.index) == told
    assert BROKE_OFF not in _said(model.requests[-1]), "that turn ended in order"
    assert turn.effects == ["half"], "the command ended with its worker"


@pytest.mark.parametrize("failure", ["launch", "refusal"])
async def test_a_message_that_begins_nothing_keeps_what_the_model_must_know(
    tmp_path, monkeypatch, failure
):
    """The message after it is told, too, that a turn broke off."""
    model = ScriptedModel([])
    request = CodexProtocol.request

    async def refuse(rpc: CodexProtocol, method: str, params: Any, **more: Any) -> Any:
        if method == "turn/start":
            raise CodexRPCError(method, -32600)
        return await request(rpc, method, params, **more)

    async def away(*_args: object) -> Any:
        raise ConnectionError("The runner is away")

    async with MovingTurn(tmp_path, model) as turn:
        await _lose_worker(turn, model)
        if failure == "launch":
            monkeypatch.setattr(turn.accessor, "ensure_runtime_artifact", away)
            expected = pytest.raises(ConnectionError)
        else:
            monkeypatch.setattr(CodexProtocol, "request", refuse)
            expected = pytest.raises(CodexRecoveryError, match=NOT_BEGUN)
        with expected:
            await turn.work(prompt="Go on.", history=CHAT)
        assert turn.state["codex_dirty"] is True
        monkeypatch.undo()
        await turn.work(prompt="Go on now.", history=CHAT)
        assert turn.state["codex_dirty"] is False
    assert BROKE_OFF in _said(model.requests[-1])


async def test_a_chat_longer_than_codex_takes_goes_on(tmp_path):
    """Codex refuses a message of more than a million characters."""
    model = ScriptedModel([])
    read = LLMMessage(
        role="assistant",
        tool_calls=[{"id": "read", "name": "read", "arguments": '{"path": "big"}'}],
    )
    result = LLMMessage(role="tool", content="x" * 50_000, tool_call_id="read")
    async with MovingTurn(tmp_path, model) as turn:
        await _lose_worker(turn, model)
        chat = [CHAT[0], *[read, result] * 30, *CHAT[1:]]
        work = await turn.work(prompt="Go on.", history=chat)
    assert work.result.output == "Done."
    said = _said(model.requests[-1])
    assert all(text in said for text in ("Do the work.", "echo half", BROKE_OFF))


async def test_a_turn_of_another_worker_never_goes_on_in_a_broken_thread(tmp_path):
    """It cannot be continued without its thread, and nothing says it was stored."""
    thread, accessor = str(uuid.uuid4()), LocalAccessor(tmp_path / "workspace")
    engine = codex_engine(
        ToolRegistry(),
        accessor,
        session=CodexSession(
            auth=auth("openrouter"),
            external_session_id=thread,
            engine_state={"provider_id": "openrouter", "codex_dirty": True},
        ),
    )
    resume = pack_turn(CodexState(thread=thread, note="Go on.", usage=Usage()))
    options = RunOptions(session_id=str(uuid.uuid4()), resume=resume)
    with pytest.raises(HandoverStateError, match="send your message again"):
        await engine.run("", "build", "openrouter/test/model", "build", options)
    assert accessor.streams == []

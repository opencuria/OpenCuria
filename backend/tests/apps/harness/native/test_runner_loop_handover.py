"""Native turns that pause at any safe point and go on in a new runner."""

from __future__ import annotations

import asyncio
import collections
import json
from typing import Any

import pytest

from apps.harness.agents.definitions import AGENT_DEFINITIONS
from apps.harness.contracts.engine import (
    EventNotStoredError,
    RunOptions,
    RunResult,
)
from apps.harness.contracts.handover import HANDOVER_FINISH, PauseGate, PauseLevel
from apps.harness.contracts.steering import SteeringChannel
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.native.turn import NativeTurn
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import LLMMessage, Usage
from apps.harness.tools import default_tool_registry
from tests.apps.harness.support.fakes import TINY_PNG
from tests.apps.harness.support.helpers import TERSE, poll_until
from tests.apps.harness.support.workers import (
    Calls,
    ScriptedModel,
    Workplace,
    ask,
    question,
    work,
)

RULES: dict[str, Any] = {
    "*": "allow",
    "question": "allow",
    "bash": {"*": "allow", "*#ask*": "ask"},
    "read": "ask",
}


class User:
    """Answers when the test does; until then every request rests."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, bool]] = []
        self.answers: dict[str, asyncio.Future[Any]] = {}

    def _answer(self, call_id: str) -> asyncio.Future[Any]:
        return self.answers.setdefault(
            call_id, asyncio.get_running_loop().create_future()
        )

    def say(self, call_id: str, answer: object) -> None:
        self._answer(call_id).set_result(answer)

    def options(self, gate: PauseGate, **fields: Any) -> RunOptions:
        async def on_permission(*, call_id: str, repeated: bool, **_ask: object) -> str:
            self.asked.append((call_id, repeated))
            waiting = asyncio.shield(self._answer(call_id))
            return await gate.rest(waiting, for_user=True)

        async def on_question(
            *, questions: list[Any], call_id: str, repeated: bool
        ) -> list[Any]:
            assert questions
            self.asked.append((call_id, repeated))
            waiting = asyncio.shield(self._answer(call_id))
            return await gate.rest(waiting, for_user=True)

        return RunOptions(
            on_permission=on_permission, on_question=on_question, pause=gate, **fields
        )


class Turn:
    """A turn whose runner is a new one after every pause."""

    def __init__(self, *steps: Calls) -> None:
        self.model, self.place, self.user = ScriptedModel(), Workplace(), User()
        self.model.scripts["prompt"] = list(steps)
        self.events: list[dict[str, Any]] = []
        self.unstorable: set[str] = set()
        self.gate = PauseGate()
        self.pauses = 0

    async def _emit(self, event: dict[str, Any]) -> None:
        if event["type"] in self.unstorable:
            raise OSError("the database is gone")
        self.events.append(event)

    def begin(self, resume: Any = None, **fields: Any) -> asyncio.Task[RunResult]:
        """Start or continue the turn in a runner of its own."""
        self.gate = PauseGate()
        self.gate.begin()
        runner = HarnessRunner(
            models=ModelBinding(StaticModelResolver(self.model).resolve),
            tools=default_tool_registry(),
            evaluator=PermissionEvaluator(),
            accessor=self.place,
            emit=self._emit,
        )
        opts = self.user.options(self.gate, resume=resume, **fields)
        prompt = "" if resume is not None else "prompt"
        return asyncio.create_task(runner.run(prompt, "build", "m", "build", opts))

    async def switch(
        self, running: asyncio.Task[RunResult], **fields: Any
    ) -> asyncio.Task[RunResult]:
        """Let the turn pause and go on elsewhere with what it wrote down."""
        self.gate.request(PauseLevel.SAFE_POINT)
        result = await asyncio.wait_for(running, 5)
        assert result.finish_reason == HANDOVER_FINISH
        self.pauses += 1
        return self.begin(json.loads(json.dumps(result.handover)), **fields)

    def kinds(self) -> collections.Counter[tuple[str, str]]:
        """Count the events that say what the turn did, per call or step."""
        return collections.Counter(
            (event["type"], str(event.get("call_id") or event.get("step")))
            for event in self.events
            if event["type"] != "part_updated"
        )


@pytest.fixture(autouse=True)
def _rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every work marked ``#ask`` and every read asks."""
    for tool, rule in RULES.items():
        monkeypatch.setitem(AGENT_DEFINITIONS["build"].permissions, tool, rule)


async def test_a_turn_can_pause_before_it_asked_the_model_anything() -> None:
    turn = Turn([work("a")])
    running = turn.begin()
    turn.gate.request(PauseLevel.SAFE_POINT)
    paused = await running
    assert (paused.finish_reason, paused.steps) == (HANDOVER_FINISH, 0)
    assert not turn.model.asked
    result = await turn.begin(json.loads(json.dumps(paused.handover)))
    assert (result.finish_reason, result.steps) == ("stop", 2)


async def test_running_tools_finish_and_the_ones_not_begun_wait() -> None:
    """Nothing new starts once the turn is to leave; what runs is kept."""
    turn = Turn([work("a"), ask("b"), work("c")], [work("d")])
    held = turn.place.hold("a")
    running = turn.begin()
    await poll_until(lambda: turn.place.done["c"] and turn.user.asked)
    turn.gate.request(PauseLevel.SAFE_POINT)
    turn.user.say("prompt-0-1", "once")
    await asyncio.sleep(0.02)
    assert turn.place.begun == {"a": 1, "c": 1}
    held.set()
    paused = await asyncio.wait_for(running, 5)
    assert paused.finish_reason == HANDOVER_FINISH

    result = await turn.begin(json.loads(json.dumps(paused.handover)))
    assert result.finish_reason == "stop"
    assert turn.place.done == {"a": 1, "b": 1, "c": 1, "d": 1}
    # Allowed is allowed: the next runner does not ask again.
    assert turn.user.asked == [("prompt-0-1", False)]


async def test_pausing_at_every_wait_changes_nothing() -> None:
    steps: list[Calls] = [
        [work("a"), ask("b"), question("which?")],
        [question("and?"), work("c")],
    ]

    async def answer(turn: Turn, *, moving: bool) -> RunResult:
        running = turn.begin()
        for number, call in enumerate(("prompt-0-1", "prompt-0-2", "prompt-1-0")):
            await poll_until(lambda call=call: call in dict(turn.user.asked))
            await asyncio.sleep(0.02)
            if moving:
                running = await turn.switch(running)
                running = await turn.switch(running)
            turn.user.say(call, "once" if number == 0 else [["this"]])
        return await asyncio.wait_for(running, 5)

    still, moving = Turn(*steps), Turn(*steps)
    expected, result = (
        await answer(still, moving=False),
        await answer(moving, moving=True),
    )
    assert moving.pauses == 6
    assert result == expected
    assert moving.kinds() == still.kinds()
    assert moving.model.seen == still.model.seen
    assert moving.place.done == still.place.done == {"a": 1, "b": 1, "c": 1}
    assert set(moving.model.asked.values()) == {1}
    # Each request was made once and then repeated, never made anew.
    fresh = [call for call, repeated in moving.user.asked if not repeated]
    assert sorted(fresh) == ["prompt-0-1", "prompt-0-2", "prompt-1-0"]


async def test_a_result_that_cannot_be_stored_ends_the_turn() -> None:
    """It must not go on as if nothing had happened, nor pretend it did not."""
    turn = Turn([work("a")], [work("b")])
    turn.unstorable = {"tool_completed"}
    with pytest.raises(EventNotStoredError):
        await turn.begin()
    assert turn.place.done == {"a": 1}
    assert turn.model.asked == {("prompt", 0): 1}


async def test_streamed_text_that_cannot_be_sent_does_not_end_the_turn() -> None:
    turn = Turn()
    turn.unstorable = {"part_updated"}
    result = await turn.begin()
    assert result.output == "prompt done"


async def test_a_stop_during_a_wait_is_no_pause() -> None:
    turn = Turn([question("which?")])
    running = turn.begin()
    await poll_until(lambda: turn.user.asked)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert turn.events[-1]["type"] == "aborted"


async def test_an_image_the_user_is_asked_for_does_not_keep_the_turn() -> None:
    turn = Turn()
    turn.place.files["/workspace/a.png"] = TINY_PNG
    steering = SteeringChannel(deliver=_ignore)
    steering.submit("look at ![a](/workspace/a.png)", skills=TERSE)
    running = turn.begin(steering=steering)
    await poll_until(lambda: turn.user.asked)
    running = await turn.switch(running)
    turn.user.say("media-/workspace/a.png", "once")
    result = await asyncio.wait_for(running, 5)
    assert result.finish_reason == "stop"
    shown = [
        message
        for message in turn.model.seen["prompt"]
        if message.role == "user" and "a.png" in str(message.content)
    ]
    assert len(shown) == 1
    assert "image" in str(shown[0].content)
    assert str(shown[0].content).count("Be brief.") == 1
    assert [repeated for _call, repeated in turn.user.asked] == [False, True]


async def test_an_image_the_user_refused_is_not_asked_for_again() -> None:
    turn = Turn()
    for name in ("a", "b"):
        turn.place.files[f"/workspace/{name}.png"] = TINY_PNG
    steering = SteeringChannel(deliver=_ignore)
    steering.submit("look at ![a](/workspace/a.png) and ![b](/workspace/b.png)")
    running = turn.begin(steering=steering)
    turn.user.say("media-/workspace/a.png", "reject")
    await poll_until(lambda: len(turn.user.asked) == 2)
    running = await turn.switch(running)
    turn.user.say("media-/workspace/b.png", "once")
    assert (await asyncio.wait_for(running, 5)).finish_reason == "stop"
    assert turn.user.asked == [
        ("media-/workspace/a.png", False),
        ("media-/workspace/b.png", False),
        ("media-/workspace/b.png", True),
    ]


async def test_a_compaction_that_is_due_happens_after_the_move(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compacted: list[int] = []

    async def compact(
        _self: HarnessRunner, turn: NativeTurn, **_options: bool
    ) -> list[LLMMessage]:
        compacted.append(len(turn.messages))
        return turn.messages

    monkeypatch.setattr(HarnessRunner, "_maybe_compact_history", compact)
    monkeypatch.setattr(
        NativeTurn, "overflowing", lambda _self, usage: usage != Usage()
    )
    turn = Turn()
    turn.place.files["/workspace/a.png"] = TINY_PNG
    steering = SteeringChannel(deliver=_ignore)
    steering.submit("look at ![a](/workspace/a.png)")
    running = turn.begin(steering=steering)
    await poll_until(lambda: turn.user.asked)
    assert not compacted
    running = await turn.switch(running)
    turn.user.say("media-/workspace/a.png", "once")
    await asyncio.wait_for(running, 5)
    # Once with the steer in the conversation, once when the turn ended.
    assert compacted == [4, 5]


async def test_the_model_hears_which_tools_it_lost_on_the_way() -> None:
    """Also when the turn moves again before it can be told."""
    turn = Turn([question("which?")])
    running = turn.begin()
    await poll_until(lambda: turn.user.asked)
    turn.gate.request(PauseLevel.SAFE_POINT)
    state: Any = (await running).handover
    state["tools"].append("gone_tool")
    running = turn.begin(state)
    await poll_until(lambda: len(turn.user.asked) == 2)
    running = await turn.switch(running)
    turn.user.say("prompt-0-0", [["this"]])
    assert (await asyncio.wait_for(running, 5)).finish_reason == "stop"
    result, notice = turn.model.seen["prompt"][-2:]
    assert (result.role, notice.role) == ("tool", "user")
    assert str(notice.content).count("gone_tool") == 1


async def _ignore(_entries: object) -> None:
    """Take steers over without a transcript."""

"""Turns of the real pinned Codex runtime that move between two workers."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from typing_extensions import override

from apps.harness.contracts.handover import (
    SKIPPED_CALL_OUTPUT,
    HandoverFailedError,
    HandoverStateError,
    PauseGate,
    PauseLevel,
)
from apps.harness.contracts.steering import SteerEntry, SteeringChannel
from apps.harness.engines.codex import departure, safe_point
from apps.harness.engines.codex.carry import open_turn
from apps.harness.engines.codex.errors import NOT_BEGUN, CodexRecoveryError
from apps.harness.engines.codex.protocol import CodexProtocol, CodexRPCError
from apps.harness.engines.shared import tasks
from common.exceptions import ConflictError
from tests.apps.harness.engines.codex.handover_fixtures import (
    UNTIL_HELD,
    Call,
    MovingTurn,
    ScriptedModel,
    bash,
    leaving,
    moved,
    notes,
    question,
    script,
    unanswered_notes,
    wait_for_user,
    working,
    write,
)
from tests.apps.harness.support.helpers import TERSE, poll_until


def _inputs(body: dict[str, Any]) -> str:
    return json.dumps(body["input"])


#: Lets a command wait for the effect of a slower one.
AFTER_ONE = "until grep -q one effects; do sleep 0.1; done; "


def _leave_at(
    request: int, gate: PauseGate, level: PauseLevel = PauseLevel.SAFE_POINT
) -> Callable[[dict[str, Any], int], Awaitable[None]]:
    """Ask the turn to leave when its model gets this request."""

    async def before(_body: dict[str, Any], number: int) -> None:
        if number == request:
            gate.request(level)

    return before


async def test_a_turn_moves_between_two_steps(tmp_path):
    """It rests in front of a request; nothing is lost and nothing repeated."""
    gate = working()
    model = ScriptedModel(
        [["First.", bash("one", UNTIL_HELD)], ["Second.", bash("two")]],
        before=_leave_at(1, gate),
    )
    async with MovingTurn(tmp_path, model) as turn:
        first = await turn.work(pause=gate)
        assert moved(first)
        assert turn.effects == ["one"]
        assert first.result.output == "First."
        assert [e["type"] for e in first.events].count("step_start") == 1
        assert not any(e["type"] == "step_finish" for e in first.events)

        second = await turn.work()
    assert (second.result.output, second.result.finish_reason) == (
        "First.Second.Done.",
        "stop",
    )
    assert turn.text() == "First.Second.Done."
    assert turn.effects == ["one", "two"]
    # Codex describes a call again when it ends.
    lifecycle = ("queued", "started", "queued", "completed")
    assert turn.shown() == [
        (kind, call) for call in ("call_1_1", "call_2_1") for kind in lifecycle
    ]
    assert second.result.usage.total_tokens == 45, "three answers of the model"
    assert [e["type"] for e in turn.events].count("step_start") == 1
    assert [e["type"] for e in turn.events].count("step_finish") == 1
    assert turn.state["codex_dirty"] is False


async def test_a_turn_moves_again_and_again(tmp_path):
    names = [f"step{number}" for number in range(4)]
    model = ScriptedModel([[bash(name, UNTIL_HELD)] for name in names])
    async with MovingTurn(tmp_path, model) as turn:
        for _ in names:
            assert moved(await turn.work(pause=leaving()))
        last = await turn.work()
    assert last.result.output == "Done."
    assert turn.effects == names
    assert last.result.usage.total_tokens == 15 * 5
    assert [index for index, _note in notes(model.requests[-1])] == sorted(
        {index for index, _note in notes(model.requests[-1])}
    )
    assert len(notes(model.requests[-1])) == 4, "one note of each worker"


async def test_calls_that_run_end_here_and_only_once(tmp_path):
    gate = working()
    calls = [bash(name, f"touch begun-{name}; {UNTIL_HELD}") for name in ("one", "two")]
    async with MovingTurn(tmp_path, ScriptedModel([calls])) as turn:

        async def leave() -> None:
            begun = turn.accessor.root.glob
            await poll_until(
                lambda: len(list(begun("begun-*"))) == len(calls), within=30
            )
            gate.request(PauseLevel.SAFE_POINT)

        leaving_soon = asyncio.create_task(leave())
        assert moved(await turn.work(pause=gate))
        await leaving_soon
        assert sorted(turn.effects) == ["one", "two"]
        await turn.work()
    assert sorted(turn.effects) == ["one", "two"]


@pytest.mark.parametrize("answer", ["once", "deny"])
async def test_a_permission_is_waited_for_in_the_next_worker(tmp_path, answer):
    """The call was asked for once; the answer decides it once."""
    gate = leaving(PauseLevel.WAITING)
    model = ScriptedModel([[write("a.txt")]])
    async with MovingTurn(tmp_path, model) as turn:
        first = await turn.work(pause=gate, asked=wait_for_user(gate), mode="plan")
        assert moved(first)
        assert not (turn.accessor.root / "a.txt").exists()
        second = await turn.work(answer=answer, mode="plan")
    assert second.result.output == "Done."
    asked = [work.permissions for work in turn.works]
    assert [len(asks) for asks in asked] == [1, 1]
    assert [asks[0]["call_id"] for asks in asked] == ["call_1_0"] * 2
    assert [asks[0]["repeated"] for asks in asked] == [False, True]
    assert (turn.accessor.root / "a.txt").exists() is (answer == "once")
    ends = ["started", "completed"] if answer == "once" else ["error"]
    assert [kind for kind, _call in turn.shown()] == ["queued", *ends]


async def test_a_question_is_waited_for_in_the_next_worker(tmp_path):
    gate = leaving(PauseLevel.WAITING)
    model = ScriptedModel([[question("Really?")]])
    async with MovingTurn(tmp_path, model) as turn:
        assert moved(await turn.work(pause=gate, asked=wait_for_user(gate)))
        assert turn.shown() == [("queued", "call_1_0"), ("started", "call_1_0")]
        second = await turn.work(answer="because")
    assert second.result.output == "Done."
    assert second.result.usage.total_tokens == 45, "each answer of the model once"
    assert [work.questions[0]["call_id"] for work in turn.works] == ["call_1_0"] * 2
    assert [work.questions[0]["repeated"] for work in turn.works] == [False, True]
    assert turn.shown()[2:] == [("completed", "call_1_0")]
    assert "because" in turn.outputs()["call_1_0"]
    assert "because" in _inputs(model.requests[-1])


async def test_calls_beside_a_waiting_one_are_neither_lost_nor_repeated(tmp_path):
    """Codex runs them; the question alone keeps the turn from its next step."""
    gate = leaving(PauseLevel.WAITING)
    model = ScriptedModel([[bash("one"), question("Really?"), bash("two")]])
    async with MovingTurn(tmp_path, model) as turn:
        first = await turn.work(pause=gate, asked=wait_for_user(gate))
        assert moved(first)
        await turn.work()
    assert sorted(turn.effects) == ["one", "two"]
    ended = [call for kind, call in turn.shown() if kind == "completed"]
    assert len(ended) == len(set(ended)) == 3
    assert {call for kind, call in turn.shown() if kind == "queued"} >= set(ended)


async def test_a_call_the_model_drops_is_no_failure(tmp_path):
    gate = leaving(PauseLevel.WAITING)
    model = ScriptedModel([[write("a.txt")]], asks_again=False)
    async with MovingTurn(tmp_path, model) as turn:
        await turn.work(pause=gate, asked=wait_for_user(gate), mode="plan")
        second = await turn.work(mode="plan")
    assert second.permissions == []
    assert turn.shown()[-1] == ("completed", "call_1_0")
    assert turn.outputs()["call_1_0"] == SKIPPED_CALL_OUTPUT


async def test_a_message_codex_had_not_read_moves_with_the_turn(tmp_path):
    """The chat shows it already; the model gets it once, in the next worker."""
    delivered: list[str] = []
    taken = asyncio.Event()

    async def deliver(entries: list[SteerEntry]) -> None:
        delivered.extend(entry.content for entry in entries)
        taken.set()

    steering = SteeringChannel(deliver)
    gate = working()

    async def steer_while_the_call_waits() -> None:
        steering.submit("and be quick", skills=TERSE)
        await taken.wait()
        gate.request(PauseLevel.SAFE_POINT)
        await gate.rest(asyncio.Event().wait(), for_user=True)

    model = ScriptedModel([[question("Really?")]])
    async with MovingTurn(tmp_path, model) as turn:
        first = await turn.work(
            pause=gate, asked=steer_while_the_call_waits, steering=steering
        )
        assert first.result.handover is not None
        state: Any = first.result.handover
        assert [entry["content"] for entry in state["unread"]] == ["and be quick"]
        second = await turn.work(steering=SteeringChannel(deliver))
    assert second.result.output == "Done."
    assert delivered == ["and be quick"]
    conversation = _inputs(model.requests[-1])
    assert conversation.count("and be quick") == conversation.count("Be brief.") == 1


async def test_a_script_goes_on_in_the_next_worker(tmp_path):
    """Code mode: a script that waits for the user is made again as a new one."""
    gate = leaving(PauseLevel.WAITING)
    ask = json.dumps(question("Really?")[1])
    model = ScriptedModel(
        [
            [
                script(
                    'await tools.exec_command({cmd: "echo one >> effects"});'
                    f"text(await tools.question({ask}))"
                )
            ],
            [script('await tools.exec_command({cmd: "echo two >> effects"})')],
        ],
        asks_again=False,
    )
    async with MovingTurn(tmp_path, model, code_mode=True) as turn:
        first = await turn.work(pause=gate, asked=wait_for_user(gate))
        assert moved(first)
        assert turn.effects == ["one"]
        note = str((first.result.handover or {})["note"])
        assert "echo one >> effects" in note.split("carried out completely")[1]
        second = await turn.work()
    assert second.result.output == "Done."
    assert turn.effects == ["one", "two"]
    assert len(notes(model.requests[-1])) == 1


class _ScriptWriter(ScriptedModel):
    """Writes a script, and after every move one with the steps that are left.

    It takes the newest note at its word. What earlier ones list as carried out
    counts only if that one does not claim to speak for the whole turn.
    """

    steps = {
        "echo one": 'await tools.exec_command({cmd: "echo one >> effects"});',
        "Really?": f"text(await tools.question({json.dumps(question('Really?')[1])}));",
        "echo two": 'await tools.exec_command({cmd: "echo two >> effects"});',
    }

    @override
    def _again(self, body: dict[str, Any]) -> list[Call | str]:
        if not (heard := unanswered_notes(body)):
            return []
        done = [note.partition("carried out completely")[2] for note in heard]
        if "since the last note like this one" not in heard[-1]:
            del done[:-1]
        return [self.write(without="".join(done))]

    def write(self, without: str = "") -> Call:
        left = [code for step, code in self.steps.items() if step not in without]
        return script("".join(left))


async def test_a_script_is_not_repeated_however_often_the_turn_moves(tmp_path):
    """The question stays open, so the later workers never see the first step."""
    model = _ScriptWriter([])
    model.rounds.append([model.write()])
    async with MovingTurn(tmp_path, model, code_mode=True) as turn:
        for _ in range(3):
            gate = leaving(PauseLevel.WAITING)
            assert moved(await turn.work(pause=gate, asked=wait_for_user(gate)))
        last = await turn.work()
    assert last.result.output == "Done."
    assert turn.effects == ["one", "two"]
    listed = ["echo one" in note for _index, note in notes(model.requests[-1])]
    assert listed == [True, False, False], "every note is in the history"


async def test_a_withdrawn_request_lets_the_turn_go_on_here(tmp_path):
    """The drain was called off while the turn already waited for its user."""
    gate = working()

    async def think_twice() -> None:
        await gate.rest(answered.wait(), for_user=True)

    answered = asyncio.Event()
    model = ScriptedModel(
        [[bash("one", UNTIL_HELD)], [bash("two")]], before=_leave_at(1, gate)
    )
    # Something else of the tree still works, so it cannot leave yet.
    gate.begin()
    async with MovingTurn(tmp_path, model) as turn:

        async def call_off() -> int:
            await poll_until(lambda: turn.effects == ["one"], within=30)
            await asyncio.sleep(1)
            requests = len(model.requests)
            gate.request(PauseLevel.STAY)
            gate.end()
            return requests

        calling_off = asyncio.create_task(call_off())
        run = await turn.work(pause=gate, asked=think_twice)
        assert await calling_off == 1, "the next request is held"
    assert run.result.finish_reason == "stop"
    assert turn.effects == ["one", "two"]
    assert len(turn.bindings) == 2, "the thread was never let go"


async def test_a_background_terminal_keeps_the_turn(tmp_path):
    """It dies with Codex, so the turn stays until it has ended."""
    gate = working()
    background: Call = (
        "exec_command",
        {"cmd": "sleep 2; echo one >> effects", "yield_time_ms": 300},
    )
    model = ScriptedModel(
        [
            [background],
            [bash("early")],
            [bash("late", AFTER_ONE + UNTIL_HELD)],
            [bash("two")],
        ],
        before=_leave_at(2, gate, PauseLevel.ALWAYS),
    )
    async with MovingTurn(tmp_path, model) as turn:
        first = await turn.work(pause=gate)
        assert moved(first)
        assert turn.effects == ["early", "one", "late"]
        await turn.work()
    assert turn.effects == ["early", "one", "late", "two"]


async def test_a_turn_that_ends_by_itself_ends_here(tmp_path):
    gate = working()
    model = ScriptedModel([], before=_leave_at(1, gate))
    async with MovingTurn(tmp_path, model) as turn:
        run = await turn.work(pause=gate)
        assert (run.result.output, run.result.handover) == ("Done.", None)
        assert turn.state["codex_dirty"] is False
        again = await turn.work(prompt="And more.")
    assert again.result.output == "Done."


async def test_a_new_message_goes_on_with_a_turn_nobody_continued(tmp_path):
    """The run was given up in between; its session is in order."""
    gate = leaving(PauseLevel.WAITING)
    model = ScriptedModel([[write("a.txt")]], asks_again=False)
    async with MovingTurn(tmp_path, model) as turn:
        await turn.work(pause=gate, asked=wait_for_user(gate), mode="plan")
        second = await turn.work(prompt="Something else.", mode="plan")
    assert second.result.output == "Done."
    assert not (turn.accessor.root / "a.txt").exists()
    assert "Something else." in _inputs(model.requests[-1])


async def test_a_cancelled_turn_does_not_leave(tmp_path):
    """The user stops the chat while the turn waits to be moved."""
    waiting = asyncio.Event()

    async def ask() -> None:
        waiting.set()
        await asyncio.Event().wait()

    model = ScriptedModel([[write("a.txt")]])
    async with MovingTurn(tmp_path, model) as turn:
        running = asyncio.create_task(
            turn.work(pause=leaving(PauseLevel.WAITING), asked=ask, mode="plan")
        )
        await asyncio.wait_for(waiting.wait(), 30)
        await asyncio.sleep(0.3)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert turn.state["codex_dirty"] is False
        second = await turn.work(prompt="Go on.", mode="plan")
    assert second.result.output == "Done."
    assert not (turn.accessor.root / "a.txt").exists()


@pytest.mark.parametrize("moment", ["interrupt", "checkpoint"])
async def test_a_turn_that_cannot_be_stored_leaves_a_usable_session(
    tmp_path, monkeypatch, moment
):
    """It ends with a clear error; the next message begins a new thread."""
    monkeypatch.setattr(tasks, "PATIENCE_SECONDS", 0.2)
    monkeypatch.setattr(tasks, "RETRY_SECONDS", 0.1)
    gate = working()
    model = ScriptedModel(
        [[bash("one", UNTIL_HELD)], [bash("two")]], before=_leave_at(1, gate)
    )
    async with MovingTurn(tmp_path, model) as turn:
        if moment == "checkpoint":
            turn.store.fail_save = True
        else:
            monkeypatch.setattr(
                departure.TurnDeparture, "finish", _fail_to_interrupt, raising=True
            )
        with pytest.raises(HandoverFailedError, match="Send another message"):
            await turn.work(pause=gate)
        assert turn.effects == ["one"]
        assert (turn.thread, turn.state["codex_dirty"]) == ("", False)
        monkeypatch.undo()
        turn.store.fail_save = False
        second = await turn.work(prompt="Go on.")
    assert second.result.output == "Done."
    assert turn.effects == ["one", "two"]
    assert "trusted_hash" not in _inputs(model.requests[-1]), "a new thread"


async def _fail_to_interrupt(_departure: object) -> None:
    raise RuntimeError("Codex did not end its turn")


async def test_a_thread_that_is_not_forgotten_moves_all_the_same(tmp_path, monkeypatch):
    """Forgetting it is only for a worker that dies before the checkpoint."""
    gate = working()
    model = ScriptedModel(
        [[bash("one", UNTIL_HELD)], [bash("two")]], before=_leave_at(1, gate)
    )
    async with MovingTurn(tmp_path, model) as turn:
        bind = turn._bind

        async def refuse(thread: str, state: dict[str, Any]) -> None:
            if not thread:
                raise ConflictError("The binding was refused")
            await bind(thread, state)

        monkeypatch.setattr(turn, "_bind", refuse)
        assert moved(await turn.work(pause=gate))
        assert (await turn.work()).result.output == "Done."
    assert turn.effects == ["one", "two"]


async def test_a_turn_codex_refuses_to_begin_changes_nothing(tmp_path, monkeypatch):
    """The session is as clean as before, with a thread and without one."""
    request, refused = CodexProtocol.request, True

    async def refuse(rpc: CodexProtocol, method: str, params: Any, **more: Any) -> Any:
        if refused and method == "turn/start":
            raise CodexRPCError(method, -32600)
        return await request(rpc, method, params, **more)

    monkeypatch.setattr(CodexProtocol, "request", refuse)
    async with MovingTurn(tmp_path, ScriptedModel([[bash("one")]])) as turn:
        with pytest.raises(CodexRecoveryError, match=NOT_BEGUN):
            await turn.work()
        assert (turn.thread, turn.state["codex_dirty"]) == ("", False)
        refused = False
        await turn.work(prompt="Do the work.")
        thread, generation = turn.thread, turn.state["codex_generation"]
        refused = True
        with pytest.raises(CodexRecoveryError, match=NOT_BEGUN):
            await turn.work(prompt="Go on.")
        assert (turn.thread, turn.state["codex_dirty"]) == (thread, False)
        assert turn.state["codex_generation"] == generation
        refused = False
        assert (await turn.work(prompt="Go on.")).result.output == "Done."
        assert turn.thread == thread
    assert turn.effects == ["one"]


async def test_an_unreadable_state_starts_nothing(tmp_path):
    async with MovingTurn(tmp_path, ScriptedModel([[bash("one", UNTIL_HELD)]])) as turn:
        await turn.work(pause=leaving())
        begun = len(turn.accessor.streams)
        with pytest.raises(HandoverStateError):
            await turn.work(resume={"thread": turn.thread})
        assert len(turn.accessor.streams) == begun
        assert turn.state["codex_dirty"] is False


async def test_a_workspace_that_is_away_only_delays_the_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(safe_point, "RETRY_SECONDS", 0.2)
    model = ScriptedModel([[bash("one", UNTIL_HELD)], [bash("two")]])
    async with MovingTurn(tmp_path, model) as turn:
        exec_wait, failures = turn.accessor.exec_wait, 0

        async def away(command: list[str], **options: Any) -> Any:
            nonlocal failures
            if command[4] in {"hold", "calls", "release"} and failures < 3:
                failures += 1
                raise ConnectionError("The runner is away")
            return await exec_wait(command, **options)

        monkeypatch.setattr(turn.accessor, "exec_wait", away)
        assert moved(await turn.work(pause=leaving()))
        assert failures == 3
        await turn.work()
    assert turn.effects == ["one", "two"]


async def test_a_subagent_finishes_before_the_turn_leaves(tmp_path):
    """It lives in the process; its answer moves with the root thread."""
    gate = working()
    root = ScriptedModel(
        [
            [
                (
                    "spawn_agent",
                    {"message": "CHILD: write two."},
                )
            ],
            [
                bash(
                    "three",
                    "until grep -q two effects; do sleep 0.1; done; " + UNTIL_HELD,
                )
            ],
            [bash("four")],
        ],
        before=_leave_at(2, gate, PauseLevel.ALWAYS),
    )
    root.namespaces["spawn_agent"] = "multi_agent_v1"
    child = ScriptedModel([[bash("two", "sleep 1; ")]], name="child")
    root.children["CHILD:"] = child
    async with MovingTurn(tmp_path, root) as turn:
        first = await turn.work(pause=gate)
        assert moved(first)
        assert turn.effects == ["two", "three"]
        state = open_turn(first.result.handover or {}, turn.thread)
        assert [agent["finished"] for agent in state.subagents.values()] == [True]
        second = await turn.work()
    assert second.result.output == "Done."
    assert turn.effects == ["two", "three", "four"]


async def test_a_long_conversation_is_shortened_before_the_turn_leaves(tmp_path):
    """Compaction asks the model itself, so the hold in front of it opens again."""
    gate = working()
    calls = [bash("one", UNTIL_HELD), bash("two", UNTIL_HELD), bash("three")]
    model = ScriptedModel([[call] for call in calls])

    async def fill_the_window(body: dict[str, Any], number: int) -> None:
        model.tokens = 1_000_000 if number == 1 else 10
        if number == 1:
            gate.request(PauseLevel.SAFE_POINT)
        if "CONTEXT CHECKPOINT" in json.dumps(body["input"][-1]):
            model.rounds.insert(0, ["A summary."])

    model.before = fill_the_window
    async with MovingTurn(tmp_path, model) as turn:
        first = await turn.work(pause=gate)
        assert moved(first)
        assert turn.effects == ["one", "two"]
        assert [e["type"] for e in first.events].count("compaction") == 1
        second = await turn.work()
    assert second.result.output == "Done."
    assert turn.effects == ["one", "two", "three"]

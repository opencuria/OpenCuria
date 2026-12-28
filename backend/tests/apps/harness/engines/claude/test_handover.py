"""Turns of the real pinned Claude CLI that move between two workers."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from apps.harness.contracts.handover import (
    HANDOVER_FINISH,
    SKIPPED_CALL_OUTPUT,
    HandoverFailedError,
    HandoverStateError,
    PauseGate,
    PauseLevel,
)
from apps.harness.contracts.steering import SteerEntry, SteeringChannel
from apps.harness.engines.claude.deferred_calls import MAX_DEFERRALS
from apps.harness.engines.claude.runtime_state import CLI_TOTAL_COST_KEY
from apps.harness.engines.shared.retelling import BROKE_OFF
from apps.harness.json_types import JsonObject
from apps.harness.permissions.evaluator import PermissionEvaluator
from tests.apps.harness.engines.claude.cli_fixtures import (
    CliRun,
)
from tests.apps.harness.engines.claude.handover_fixtures import (
    MovingTurn,
    ScriptedModel,
    bash,
    question,
    results,
    said,
)
from tests.apps.harness.support.helpers import TERSE


def _leaving(level: PauseLevel = PauseLevel.SAFE_POINT) -> PauseGate:
    """Return the gate of a run that is to leave at its first safe point.

    The run works from the start, like every run its tree counts.
    """
    gate = PauseGate()
    gate.begin()
    gate.request(level)
    return gate


def _wait_for_user(gate: PauseGate) -> Callable[[], Awaitable[None]]:
    """Return a user who never answers in this worker."""

    async def wait() -> None:
        await gate.rest(asyncio.Event().wait(), for_user=True)

    return wait


def _drop_mark(turn: MovingTurn) -> None:
    """Lose the entry that marks the deferred call from the transcript."""
    lines = turn.transcript.read_text().splitlines(keepends=True)
    kept = [line for line in lines if "hook_deferred_tool" not in line]
    assert len(kept) < len(lines)
    turn.transcript.write_text("".join(kept))


async def test_a_call_moves_and_runs_once_under_its_id(tmp_path):
    turn = MovingTurn(tmp_path, ScriptedModel([[bash("one")], [bash("two")]]))
    first = await turn.work(pause=_leaving())
    assert first.result.finish_reason == HANDOVER_FINISH
    assert turn.effects == []
    assert turn.shown() == [("queued", "call-1-0")]
    assert not any(event["type"] == "step_finish" for event in first.events)

    second = await turn.work()
    assert (second.result.output, second.result.finish_reason) == (
        "fixture answer",
        "stop",
    )
    assert turn.effects == ["one", "two"]
    assert turn.shown() == [
        ("queued", "call-1-0"),
        ("started", "call-1-0"),
        ("completed", "call-1-0"),
        ("queued", "call-2-0"),
        ("started", "call-2-0"),
        ("completed", "call-2-0"),
    ]
    steps = [
        (event["type"], event["step"])
        for run in turn.runs
        for event in run.events
        if event["type"] in {"step_start", "step_finish"}
    ]
    assert steps == [
        ("step_start", 1),
        ("step_finish", 1),
        ("step_start", 2),
        ("step_finish", 2),
        ("step_start", 3),
        ("step_finish", 3),
    ]


async def test_what_a_moved_turn_used_is_what_an_unmoved_one_uses(tmp_path):
    def usage(turn: MovingTurn) -> tuple[Any, ...]:
        ends = [
            event
            for run in turn.runs
            for event in run.events
            if event["type"] == "step_finish"
        ]
        total = turn.runs[-1].result
        return (
            total.usage.prompt_tokens,
            total.usage.completion_tokens,
            total.steps,
            [event["tokens"] for event in ends],
        )

    messages = [[bash("one")], [bash("two")]]
    still = MovingTurn(tmp_path / "still", ScriptedModel(list(messages)))
    await still.work()
    moved = MovingTurn(tmp_path / "moved", ScriptedModel(list(messages)))
    await moved.work(pause=_leaving())
    await moved.work(pause=_leaving())
    await moved.work()
    assert usage(moved) == usage(still)
    # Each process also asks for a recap of the chat, which the CLI counts.
    end = moved.runs[-1].result
    assert end.cost == pytest.approx(end.metadata[CLI_TOTAL_COST_KEY])
    assert end.cost > max(run.result.cost for run in moved.runs[:-1])


async def test_the_next_turn_counts_only_its_own_cost(tmp_path):
    """The CLI counts the whole conversation; a moved turn does not begin anew."""
    turn = MovingTurn(tmp_path, ScriptedModel([]))
    before = (await turn.work()).result.metadata[CLI_TOTAL_COST_KEY]
    turn.model = ScriptedModel([[bash("one")]])
    known = {CLI_TOTAL_COST_KEY: before}
    await turn.work(prompt="Go on.", pause=_leaving(), engine_state=known)
    after = (await turn.work(engine_state=known)).result
    assert turn.states[-1][CLI_TOTAL_COST_KEY] == pytest.approx(before)
    assert after.cost == pytest.approx(after.metadata[CLI_TOTAL_COST_KEY] - before)
    assert after.usage.total_tokens == 21, "two answers of the model"


async def test_calls_refused_beside_the_first_go_on_under_their_ids(tmp_path):
    """The CLI keeps one call; the model asks for the others under new ids."""
    calls = [bash("one"), bash("two"), question("really?"), bash("two")]
    turn = MovingTurn(tmp_path, ScriptedModel([calls]))
    await turn.work(pause=_leaving())
    assert sorted(turn.shown()) == [("queued", f"call-1-{n}") for n in range(4)]

    second = await turn.work()
    assert second.result.output == "fixture answer"
    assert turn.effects == ["one", "two", "two"]
    assert turn.runs[1].questions == ["call-1-2"]
    shown = turn.shown()
    for number in range(4):
        key = f"call-1-{number}"
        assert [kind for kind, call in shown if call == key] == [
            "queued",
            "started",
            "completed",
        ]
    assert {call for _kind, call in shown} == {f"call-1-{n}" for n in range(4)}
    assert "fixture answer" in turn.outputs()["call-1-2"]


async def test_a_refused_call_the_model_drops_is_no_failure(tmp_path):
    turn = MovingTurn(
        tmp_path, ScriptedModel([[bash("one"), bash("two")]], asks_again=False)
    )
    await turn.work(pause=_leaving())
    await turn.work()
    assert turn.effects == ["one"]
    assert ("error", "call-1-1") not in turn.shown()
    assert turn.outputs()["call-1-1"] == SKIPPED_CALL_OUTPUT


@pytest.mark.parametrize("mode", ["build", "plan"])
@pytest.mark.parametrize("answer", ["once", "deny"])
async def test_a_permission_is_waited_for_in_the_next_worker(tmp_path, mode, answer):
    """The call was asked for once; the answer decides it once."""
    turn = MovingTurn(tmp_path, ScriptedModel([[("Bash", {"command": "ls . #ask"})]]))
    gate = _leaving(PauseLevel.WAITING)
    first = await turn.work(pause=gate, permission_hook=_wait_for_user(gate), mode=mode)
    assert first.result.finish_reason == HANDOVER_FINISH
    second = await turn.work(permission_response=answer, mode=mode)
    asked = [run.permissions for run in turn.runs]
    assert [len(asks) for asks in asked] == [1, 1]
    assert [asks[0]["call_id"] for asks in asked] == ["call-1-0"] * 2
    assert [asks[0]["repeated"] for asks in asked] == [False, True]
    assert second.result.output == "fixture answer"
    ends = ["started", "completed"] if answer == "once" else ["error"]
    assert [kind for kind, _call in turn.shown()] == ["queued", *ends]


async def test_a_permission_outlives_a_rule_that_changed(tmp_path):
    """Whoever was asked decides, although the call would now pass unasked."""
    turn = MovingTurn(tmp_path, ScriptedModel([[("Bash", {"command": "echo x #ask"})]]))
    gate = _leaving(PauseLevel.WAITING)
    await turn.work(pause=gate, permission_hook=_wait_for_user(gate))
    second = await turn.work(
        evaluator=PermissionEvaluator(global_rules={"bash": "allow"}),
        permission_response="deny",
    )
    assert len(second.permissions) == 1
    assert turn.shown()[-1] == ("error", "call-1-0")


async def test_what_was_approved_once_stays_approved(tmp_path):
    ask = ("Bash", {"command": "echo x #ask"})
    turn = MovingTurn(tmp_path, ScriptedModel([[ask], [bash("one")], [ask]]))
    gate = PauseGate()
    gate.begin()

    async def move_after_the_answer() -> None:
        gate.request(PauseLevel.SAFE_POINT)

    first = await turn.work(pause=gate, permission_hook=move_after_the_answer)
    assert first.result.finish_reason == HANDOVER_FINISH
    second = await turn.work()
    assert turn.effects == ["one"]
    assert (len(first.permissions), len(second.permissions)) == (1, 0)
    assert [kind for kind, _call in turn.shown()].count("completed") == 3


async def test_a_question_is_waited_for_in_the_next_worker(tmp_path):
    turn = MovingTurn(tmp_path, ScriptedModel([[question("really?")]]))
    gate = _leaving(PauseLevel.WAITING)
    await turn.work(pause=gate, question_hook=_wait_for_user(gate))
    assert turn.shown() == [("queued", "call-1-0"), ("started", "call-1-0")]
    second = await turn.work()
    assert second.result.output == "fixture answer"
    assert [run.questions for run in turn.runs] == [["call-1-0"], ["call-1-0"]]
    assert turn.shown()[2:] == [("completed", "call-1-0")]
    assert "fixture answer" in turn.outputs()["call-1-0"]


async def test_a_call_can_be_put_off_again_and_again(tmp_path):
    turn = MovingTurn(tmp_path, ScriptedModel([[bash("one"), bash("two")]]))
    for _ in range(3):
        run = await turn.work(pause=_leaving())
        assert run.result.finish_reason == HANDOVER_FINISH
    assert turn.effects == []
    await turn.work()
    assert turn.effects == ["one", "two"]
    kinds = [kind for kind, _call in turn.shown()]
    assert (kinds.count("queued"), kinds.count("completed")) == (2, 2)


async def test_a_call_that_never_gets_to_run_ends_the_turn(tmp_path):
    """A run that is only handed around must not live for ever."""
    turn = MovingTurn(tmp_path, ScriptedModel([[bash("one")]]))
    await turn.work(pause=_leaving())
    state = json.loads(json.dumps(turn.runs[0].result.handover))
    state["pending"]["deferrals"] = MAX_DEFERRALS
    with pytest.raises(HandoverFailedError, match="does not pause"):
        await turn.work(pause=_leaving(), resume=state)
    assert turn.effects == []


@pytest.mark.parametrize(
    "call",
    [question("really?"), ("Bash", {"command": "ls . #ask"})],
    ids=["question", "permission"],
)
async def test_a_call_that_waits_for_its_user_may_move_any_number_of_times(
    tmp_path, call
):
    """Each worker took it up; only the user takes long."""
    turn = MovingTurn(tmp_path, ScriptedModel([[call]]))

    async def wait_and_leave(state: JsonObject | None) -> CliRun:
        gate = _leaving(PauseLevel.WAITING)
        wait = _wait_for_user(gate)
        return await turn.work(
            pause=gate, question_hook=wait, permission_hook=wait, resume=state
        )

    first = await wait_and_leave(None)
    state = json.loads(json.dumps(first.result.handover))
    state["pending"]["deferrals"] = MAX_DEFERRALS
    again = await wait_and_leave(state)
    assert again.result.finish_reason == HANDOVER_FINISH
    left: Any = again.result.handover
    assert left["pending"]["deferrals"] == 1, "it counts anew"
    last = await turn.work()
    assert last.result.output == "fixture answer"
    assert turn.shown()[-1] == ("completed", "call-1-0")


async def test_a_message_the_cli_had_not_read_moves_with_the_turn(tmp_path):
    """The chat shows it already; the model gets it once, in the next worker."""
    delivered: list[str] = []
    taken = asyncio.Event()

    async def deliver(entries: list[SteerEntry]) -> None:
        delivered.extend(entry.content for entry in entries)
        taken.set()

    steering = SteeringChannel(deliver)
    gate = PauseGate()
    gate.begin()

    async def steer_while_the_call_waits() -> None:
        steering.submit("and be quick", skills=TERSE)
        await taken.wait()
        await asyncio.sleep(0.3)  # The engine writes it to the CLI.
        gate.request(PauseLevel.SAFE_POINT)
        await gate.clearance()

    turn = MovingTurn(tmp_path, ScriptedModel([[("Bash", {"command": "echo x #ask"})]]))
    first = await turn.work(
        pause=gate, permission_hook=steer_while_the_call_waits, steering=steering
    )
    assert first.result.handover is not None
    state: Any = first.result.handover
    assert [entry["content"] for entry in state["arrived"]] == ["and be quick"]
    second = await turn.work(steering=SteeringChannel(deliver))
    assert second.result.output == "fixture answer"
    assert delivered == ["and be quick"]
    conversation = json.dumps(second.requests[-1]["messages"])
    assert conversation.count("and be quick") == conversation.count("Be brief.") == 1


async def test_a_subagent_finishes_before_the_turn_leaves(tmp_path):
    """Its calls are never put off; the main agent's next one is."""
    prompt = "SUBAGENT: write two."

    def model(payload: dict[str, Any], number: int) -> bytes:
        side = child if prompt in json.dumps(payload["messages"][0]) else main
        return side(payload, number)

    main = ScriptedModel(
        [
            [
                (
                    "Agent",
                    {
                        "description": "write",
                        "prompt": prompt,
                        "subagent_type": "general-purpose",
                        "run_in_background": False,
                    },
                )
            ],
            [bash("three")],
        ]
    )
    child = ScriptedModel([[bash("two")]], name="child")
    turn = MovingTurn(tmp_path, model)
    gate = PauseGate()
    gate.begin()
    child_events: list[tuple[str, dict[str, Any]]] = []

    def leave_with_the_child(payload: dict[str, Any], number: int) -> bytes:
        if prompt in json.dumps(payload["messages"][0]):
            gate.request(PauseLevel.ALWAYS)
        return model(payload, number)

    turn.model = leave_with_the_child
    first = await turn.work(pause=gate, child_events=child_events)
    assert first.result.finish_reason == HANDOVER_FINISH
    assert turn.effects == ["two"]
    kinds = [event["type"] for _parent, event in child_events]
    assert kinds.count("tool_completed") == 1
    assert "tool_error" not in kinds
    turn.model = model
    second = await turn.work()
    assert second.result.output == "fixture answer"
    assert turn.effects == ["two", "three"]


async def test_a_background_task_ends_before_the_turn_leaves(tmp_path):
    background = {
        "command": "sleep 1; echo one >> effects",
        "run_in_background": True,
    }
    wait = "until grep -q one effects; do sleep 0.1; done; sleep 0.5"
    messages = [
        [("Bash", background)],
        [bash("early")],
        [("Bash", {"command": wait})],
        [bash("two")],
    ]
    turn = MovingTurn(tmp_path, ScriptedModel(messages))
    gate = PauseGate()
    gate.begin()
    model = turn.model

    def leave_with_the_task(payload: dict[str, Any], number: int) -> bytes:
        if results(payload):
            gate.request(PauseLevel.ALWAYS)
        return model(payload, number)

    turn.model = leave_with_the_task
    first = await turn.work(pause=gate)
    assert first.result.finish_reason == HANDOVER_FINISH
    assert turn.effects == ["early", "one"], "the agent went on beside its task"
    turn.model = model
    await turn.work()
    assert turn.effects == ["early", "one", "two"]


async def test_a_turn_that_ends_by_itself_ends_here(tmp_path):
    turn = MovingTurn(tmp_path, ScriptedModel([]))
    run = await turn.work(pause=_leaving())
    assert (run.result.output, run.result.handover) == ("fixture answer", None)
    assert run.result.finish_reason == "stop"


async def test_a_new_message_does_not_carry_out_a_call_nobody_continues(tmp_path):
    """The run of that call was given up; its session goes on as after any other."""
    turn = MovingTurn(tmp_path, ScriptedModel([[bash("one")]]))
    await turn.work(pause=_leaving())
    left = turn.binding
    assert not left.open
    second = await turn.work(prompt="Something else.")
    assert second.result.output == "fixture answer"
    assert turn.binding == left
    asked = next(item for item in second.requests if item.get("tools"))
    assert "interrupted" in results(asked)["call-1-0"]
    assert BROKE_OFF not in said(asked)
    assert turn.effects == []
    assert ("started", "call-1-0") not in turn.shown()


async def test_a_turn_whose_call_is_lost_ends_instead_of_idling(tmp_path):
    turn = MovingTurn(tmp_path, ScriptedModel([[bash("one")]]))
    await turn.work(pause=_leaving())
    _drop_mark(turn)
    with pytest.raises(HandoverFailedError, match="lost the call"):
        await asyncio.wait_for(turn.work(), 30)
    assert turn.effects == []


async def test_a_turn_never_goes_on_without_its_session(tmp_path):
    turn = MovingTurn(tmp_path, ScriptedModel([[bash("one")]]))
    await turn.work(pause=_leaving())
    turn.transcript.unlink()
    opened: list[dict[str, Any]] = []
    with pytest.raises(HandoverFailedError, match="its session is gone"):
        await turn.work(opened=opened)
    assert (opened, turn.effects) == ([], [])


async def test_an_unreadable_state_starts_no_cli(tmp_path):
    turn = MovingTurn(tmp_path, ScriptedModel([[bash("one")]]))
    await turn.work(pause=_leaving())
    broken: JsonObject = {"step": "many"}
    with pytest.raises(HandoverStateError):
        await turn.work(resume=broken)
    assert turn.effects == []


async def test_a_cancelled_turn_does_not_leave(tmp_path):
    """The user stops the chat in the instant in which the turn is to move."""
    gate = _leaving(PauseLevel.WAITING)
    waiting = asyncio.Event()

    async def wait_for_user() -> None:
        waiting.set()
        await asyncio.Event().wait()

    turn = MovingTurn(tmp_path, ScriptedModel([[("Bash", {"command": "echo x #ask"})]]))
    running = asyncio.create_task(turn.work(pause=gate, permission_hook=wait_for_user))
    await asyncio.wait_for(waiting.wait(), 30)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert turn.effects == []

"""The note that tells the model where another worker left its turn."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest

from apps.harness.engines.codex.activity import EndedAction, EndedAgent, TurnActivity
from apps.harness.engines.codex.carry import PutOffCall
from apps.harness.engines.codex.continuation import continuation_note
from apps.harness.engines.codex.session_store import OpenCalls

NOW = datetime(2026, 12, 26, 5, 0, tzinfo=UTC)
NOTHING_OPEN = OpenCalls(calls={}, scripts=0, carried_out=[], fits=True)


def _activity(rounds: int, *ended: EndedAction | EndedAgent) -> TurnActivity:
    activity = TurnActivity("root", "turn", agents=dict, is_managed=lambda _item: False)
    activity.rounds = rounds
    for one in ended:
        if isinstance(one, EndedAction):
            activity.ended_actions.append(one)
        else:
            activity.ended_agents.append(one)
    return activity


def _action(key: str, began: int, ended: int, **fields: Any) -> EndedAction:
    known: dict[str, Any] = {
        "title": f"$ {key}",
        "failed": False,
        "result": f"{key} said",
        **fields,
    }
    return EndedAction(id=key, began=began, ended=ended, **known)


def _note(
    activity: TurnActivity,
    found: OpenCalls = NOTHING_OPEN,
    put_off: Sequence[PutOffCall] = (),
    *,
    at: datetime = NOW,
    moved_before: bool = False,
) -> str:
    return continuation_note(at, activity, found, put_off, moved_before=moved_before)


def test_a_turn_with_nothing_open_only_learns_that_it_moved():
    note = _note(_activity(3))
    assert "2026-12-26T05:00:00+00:00" in note
    assert "Make them again" not in note
    assert "Do not make them again" not in note
    assert "Scripts" not in note
    assert "ended" not in note


def test_a_note_is_never_the_same_twice():
    """Codex drops one that repeats the last."""
    later = NOW.replace(microsecond=1)
    assert _note(_activity(0)) != _note(_activity(0), at=later)


def test_calls_that_were_put_off_are_listed_with_their_exact_arguments():
    arguments = {"path": "ä\n b", "content": 'x"y'}
    calls = [PutOffCall("a", "mcp_test_write", arguments), PutOffCall("b", "ask", {})]
    note = _note(_activity(0), put_off=calls)
    assert '- mcp_test_write\n  {"path": "ä\\n b", "content": "x\\"y"}' in note
    assert "- ask\n  {}" in note
    assert note.index("Make them again now") < note.index("- mcp_test_write")


def test_what_ended_in_the_open_round_was_carried_out():
    """The history may call it aborted; earlier rounds are recorded as they were."""
    activity = _activity(
        2, _action("old", 1, 1), _action("new", 2, 2), _action("bad", 2, 2, failed=True)
    )
    note = _note(activity)
    assert "old" not in note
    assert "- $ new\n  succeeded: new said" in note
    assert "- $ bad\n  failed: bad said" in note


def test_what_a_script_did_in_earlier_rounds_is_listed_too():
    activity = _activity(3, _action("first", 1, 1), _action("other", 1, 1))
    found = OpenCalls(calls={"s": "exec"}, scripts=1, carried_out=["first"], fits=True)
    note = _note(activity, found)
    assert "$ first" in note
    assert "$ other" not in note
    assert "Scripts you had running were stopped" in note


def test_commands_left_running_and_subagents_are_accounted_for():
    activity = _activity(
        5,
        _action("server", 1, 4),
        EndedAgent("Helper", "t-1", "It is done.", 4),
        EndedAgent("Early", "t-0", "Known.", 2),
    )
    note = _note(activity)
    assert "their sessions are gone:\n- $ server\n  succeeded: server said" in note
    assert "- Helper (thread t-1)\n  It is done." in note
    assert "Early" not in note, "the model has that answer"


def test_a_note_only_speaks_for_the_calls_it_knows_of():
    """The history also shows calls of earlier turns and calls of earlier workers."""
    activity = _activity(0, _action("new", 0, 0))
    first, second = _note(activity), _note(activity, moved_before=True)
    assert "Every other call that you made in this turn and" in first
    assert "earlier notes" not in first
    assert "Every other call that you made since the last note like this one" in second
    assert "do not repeat what they list as carried out" in second


def test_all_that_was_carried_out_is_listed_before_the_rest_is_denied():
    activity = _activity(3, _action("fast", 1, 1), _action("slow", 1, 2))
    found = OpenCalls({"s": "exec"}, 1, ["fast", "slow"], fits=True)
    note = _note(activity, found)
    listed = max(note.index("- $ fast"), note.index("- $ slow"))
    assert listed < note.index("Every other call")
    assert listed < note.index("only those listed above as carried out or ended")


@pytest.mark.parametrize("count", [40, 500])
def test_every_call_that_was_carried_out_can_be_told_from_the_others(count):
    """Results are cut short, and long commands where they are alike."""
    hosts = [f"{'deep/' * 60} host{number}" for number in range(count)]
    note = _note(
        _activity(0, *(_action(host, 0, 0, result="x" * 4000) for host in hosts))
    )
    named = [line for line in note.splitlines() if line.startswith("- $ deep/")]
    assert [line.split()[-1] for line in named] == [x.split()[-1] for x in hosts]
    assert note.count("  succeeded: ") == count
    assert " [cut] " in note
    assert len(note) < 60_000


def test_calls_there_is_no_room_for_are_not_denied():
    note = _note(_activity(0, *(_action(f"c{number}", 0, 0) for number in range(503))))
    assert "- 3 before these, for which there is no room here. Find out what" in note
    assert "- $ c2\n" not in note
    assert "- $ c3\n" in note


def test_short_results_leave_their_share_to_long_ones():
    note = _note(
        _activity(
            0,
            *(_action(f"c{number}", 0, 0, result="ok") for number in range(20)),
            _action("long", 0, 0, result="x" * 5000),
            _action("longer", 0, 0, result="y" * 50_000 + " the end"),
        )
    )
    assert note.count("  succeeded: ok\n") == 20
    assert 3000 < note.count("x") < 4000
    assert note.count("y") > 3000
    assert " the end\n" in note
    assert len(note) < 10_000

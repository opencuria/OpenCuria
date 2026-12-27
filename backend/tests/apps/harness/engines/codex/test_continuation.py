"""The note that tells the model where another worker left its turn."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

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


def test_a_turn_with_nothing_open_only_learns_that_it_moved():
    note = continuation_note(NOW, _activity(3), NOTHING_OPEN, [])
    assert "2026-12-26T05:00:00+00:00" in note
    assert "Make them again" not in note
    assert "Do not make them again" not in note
    assert "Scripts" not in note
    assert "ended" not in note


def test_a_note_is_never_the_same_twice():
    """Codex drops one that repeats the last."""
    later = NOW.replace(microsecond=1)
    first, second = (
        continuation_note(at, _activity(0), NOTHING_OPEN, []) for at in (NOW, later)
    )
    assert first != second


def test_calls_that_were_put_off_are_listed_with_their_exact_arguments():
    arguments = {"path": "ä\n b", "content": 'x"y'}
    calls = [PutOffCall("a", "mcp_test_write", arguments), PutOffCall("b", "ask", {})]
    note = continuation_note(NOW, _activity(0), NOTHING_OPEN, calls)
    assert '- mcp_test_write\n  {"path": "ä\\n b", "content": "x\\"y"}' in note
    assert "- ask\n  {}" in note
    assert note.index("Make them again now") < note.index("- mcp_test_write")


def test_what_ended_in_the_open_round_was_carried_out():
    """The history may call it aborted; earlier rounds are recorded as they were."""
    activity = _activity(
        2, _action("old", 1, 1), _action("new", 2, 2), _action("bad", 2, 2, failed=True)
    )
    note = continuation_note(NOW, activity, NOTHING_OPEN, [])
    assert "old" not in note
    assert "- $ new\n  succeeded: new said" in note
    assert "- $ bad\n  failed: bad said" in note


def test_what_a_script_did_in_earlier_rounds_is_listed_too():
    activity = _activity(3, _action("first", 1, 1), _action("other", 1, 1))
    found = OpenCalls(calls={"s": "exec"}, scripts=1, carried_out=["first"], fits=True)
    note = continuation_note(NOW, activity, found, [])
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
    note = continuation_note(NOW, activity, NOTHING_OPEN, [])
    assert "their sessions are gone:\n- $ server\n  succeeded: server said" in note
    assert "- Helper (thread t-1)\n  It is done." in note
    assert "Early" not in note, "the model has that answer"


def test_a_note_stays_short_however_much_happened():
    activity = _activity(
        0, *(_action(f"c{number}", 0, 0, result="x" * 4000) for number in range(100))
    )
    note = continuation_note(NOW, activity, NOTHING_OPEN, [])
    assert "- 68 earlier ones" in note
    assert "$ c99" in note
    assert "$ c67\n" not in note
    assert " [cut]" in note
    assert len(note) < 12_000

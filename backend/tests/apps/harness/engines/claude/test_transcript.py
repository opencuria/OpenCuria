"""Tests for reading a deferred call from a stored transcript."""

from __future__ import annotations

from typing import Any

from apps.harness.engines.claude.transcript import is_complete, without_deferral


def _entry(uuid: str, parent: str | None, **more: Any) -> dict[str, Any]:
    return {"type": "user", "uuid": uuid, "parentUuid": parent, **more}


def _asks(uuid: str, parent: str | None, message: str, *calls: str) -> dict[str, Any]:
    content = [{"type": "tool_use", "id": call, "name": "Bash"} for call in calls]
    fields = {"message": {"id": message, "role": "assistant", "content": content}}
    return _entry(uuid, parent, **fields) | {"type": "assistant"}


def _answer(uuid: str, parent: str, call: str) -> dict[str, Any]:
    content = [{"type": "tool_result", "tool_use_id": call, "content": "ok"}]
    return _entry(uuid, parent, message={"role": "user", "content": content})


def _mark(uuid: str, parent: str, call: str) -> dict[str, Any]:
    fields = {"type": "hook_deferred_tool", "toolUseID": call}
    return _entry(uuid, parent, attachment=fields) | {"type": "attachment"}


def _paused() -> list[dict[str, Any]]:
    """Return a transcript that stops at "a" and refused "b" beside it."""
    return [
        _entry("1", None, message={"role": "user", "content": "go"}),
        {"type": "summary", "summary": "no part of the chain"},
        # The CLI stores each block of a message as an entry of its own.
        _asks("2", "1", "m", "a"),
        _asks("3", "2", "m", "b"),
        _mark("4", "3", "a"),
        _answer("5", "4", "b"),
    ]


def test_a_transcript_with_all_the_cli_wrote_is_complete():
    assert is_complete(_paused(), 0, "a")
    assert is_complete(_paused(), 2, "a")


def test_a_transcript_with_a_gap_is_not_complete():
    """Every entry this process wrote is needed; what was restored is known."""
    entries = _paused()
    for lost in (0, 2, 3, 4, 5):
        assert not is_complete(entries[:lost] + entries[lost + 1 :], 0, "a"), lost


def test_a_call_that_ran_after_all_does_not_wait():
    assert not is_complete([*_paused(), _answer("6", "5", "a")], 0, "a")
    assert not is_complete(_paused(), 0, "b")


def test_a_chain_that_runs_in_a_circle_ends():
    entries = _paused()
    entries[0]["parentUuid"] = "3"
    assert not is_complete(entries, 0, "a")


def test_a_call_nobody_continues_loses_its_mark():
    entries = _paused()
    begun = without_deferral([*entries, _entry("6", "5")])
    assert [entry.get("uuid") for entry in begun] == ["1", None, "2", "3", "5", "6"]
    assert begun[4]["parentUuid"] == "3"
    assert entries[5]["parentUuid"] == "4", "the stored entries stay as they are"


def test_marks_that_follow_each_other_all_go():
    entries = [*_paused(), _mark("6", "4", "c"), _entry("7", "6")]
    begun = without_deferral(entries)
    assert [entry.get("uuid") for entry in begun] == ["1", None, "2", "3", "5", "7"]
    assert begun[-1]["parentUuid"] == "3"


def test_the_mark_of_a_call_that_ran_stays():
    entries = [*_paused(), _answer("6", "5", "a")]
    assert without_deferral(entries) == entries


def test_entries_of_unknown_shape_are_left_alone():
    entries: list[dict[str, Any]] = [
        {"type": "assistant", "message": "text"},
        {"type": "attachment", "attachment": None},
        {"type": "attachment", "attachment": {"type": "other"}},
        {"type": "user", "message": {"content": "text"}},
    ]
    assert without_deferral(entries) == entries
    assert not is_complete(entries, 0, "a")

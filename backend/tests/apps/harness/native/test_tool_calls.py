"""Tests for assembling tool calls from streamed provider fragments."""

from __future__ import annotations

import pytest

from apps.harness.native.tool_calls import ToolCallAssembler, parse_arguments


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"a": 1}, {"a": 1}),
        ('{"a": 1}', {"a": 1}),
        ("  ", {}),
        ("{broken", {}),
        ("[1, 2]", {}),
        (None, {}),
        (3, {}),
    ],
)
def test_arguments_parse_to_an_object_or_nothing(raw, expected) -> None:
    assert parse_arguments(raw) == expected


def _calls(*fragments: object, step: int = 1) -> list[tuple[str, str, str, str]]:
    assembler = ToolCallAssembler(step)
    for fragment in fragments:
        assembler.add(fragment)
    return [
        (call.call_id, call.name, call.raw_arguments, call.queued_id)
        for call in assembler.calls()
    ]


def test_indexed_fragments_concatenate_their_arguments() -> None:
    assert _calls(
        {"index": 0, "id": "call_a", "name": "read", "arguments": '{"path":'},
        {"index": 0, "arguments": '"/w/a"}'},
    ) == [("call_a", "read", '{"path":"/w/a"}', "call_a")]


def test_a_slot_is_queued_on_its_first_named_fragment_only() -> None:
    assembler = ToolCallAssembler(2)
    assert assembler.add({"index": 0, "arguments": "{"}) is None
    queued = assembler.add({"index": 0, "name": "bash"})
    assert queued is not None
    assert queued.queued_id == "call-2-0"
    assert assembler.add({"index": 0, "name": "bash", "arguments": "}"}) is None
    assert assembler.add("not a fragment") is None


def test_a_late_real_id_replaces_the_provisional_one() -> None:
    assert _calls(
        {"index": 0, "name": "read", "arguments": "{}"},
        {"index": 0, "id": "call_real"},
    ) == [("call_real", "read", "{}", "call-1-0")]


def test_numeric_slots_sort_numerically_and_others_keep_their_order() -> None:
    calls = _calls(
        {"index": "item_b", "name": "b"},
        {"index": 10, "name": "ten"},
        {"index": 2, "name": "two"},
        {"index": "item_a", "name": "a"},
    )
    assert [name for _, name, _, _ in calls] == ["two", "ten", "b", "a"]
    assert calls[2][0] == "item_b"


@pytest.mark.parametrize("index", [0, False])
def test_zero_and_false_are_usable_indexes(index) -> None:
    """They key one slot; only a missing or empty index groups by call id."""
    calls = _calls(
        {"index": index, "name": "read", "arguments": '{"a":'},
        {"index": index, "arguments": "1}"},
    )
    assert calls == [(f"call-1-{index}", "read", '{"a":1}', f"call-1-{index}")]


def test_fragments_without_an_index_group_by_call_id() -> None:
    calls = _calls(
        {"id": "a", "name": "read", "arguments": '{"p":'},
        {"id": "b", "name": "read", "arguments": "{}"},
        {"id": "a", "arguments": "1}"},
    )
    assert calls == [
        ("a", "read", '{"p":1}', "a"),
        ("b", "read", "{}", "b"),
    ]


def test_id_less_fragments_continue_the_active_call() -> None:
    calls = _calls(
        {"name": "bash", "arguments": '{"command":'},
        {"arguments": '"ls"}'},
        {"name": "read", "arguments": "{}"},
    )
    assert [(c[0], c[1], c[2]) for c in calls] == [
        ("call-1-0", "bash", '{"command":"ls"}'),
        ("call-1-1", "read", "{}"),
    ]


def test_a_named_fragment_after_an_identified_call_opens_a_new_one() -> None:
    calls = _calls(
        {"id": "x", "name": "bash", "arguments": "{}"},
        {"name": "bash", "arguments": "{}"},
    )
    assert [c[0] for c in calls] == ["x", "call-1-1"]


def test_a_reused_index_with_a_new_id_is_split_off() -> None:
    calls = _calls(
        {"index": 0, "id": "first", "name": "read", "arguments": "{}"},
        {"index": 0, "id": "second", "name": "bash", "arguments": '{"c":'},
        {"index": 0, "id": "second", "arguments": "1}"},
        {"index": 0, "id": "first", "arguments": ""},
    )
    assert calls == [
        ("first", "read", "{}", "first"),
        ("second", "bash", '{"c":1}', "second"),
    ]


def test_a_known_call_id_stays_in_its_slot_across_indexes() -> None:
    calls = _calls(
        {"index": 0, "id": "a", "name": "read", "arguments": '{"p":'},
        {"index": 1, "id": "a", "arguments": "2}"},
    )
    assert calls == [("a", "read", '{"p":2}', "a")]


def test_object_arguments_and_nameless_slots() -> None:
    calls = _calls(
        {"index": 0, "name": "read", "arguments": {"path": "/w"}},
        {"index": 1, "arguments": "{}"},
    )
    assert calls == [("call-1-0", "read", '{"path": "/w"}', "call-1-0")]

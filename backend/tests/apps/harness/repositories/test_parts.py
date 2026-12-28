"""Tests for persisting harness message parts (timeline, tool calls, steps)."""

from __future__ import annotations

import uuid
from unittest.mock import Mock

import pytest
from django.db import OperationalError

from apps.harness.json_types import JsonObject
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.repositories import parts as parts_module
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository as Parts
from apps.harness.repositories.sessions import HarnessSessionRepository

pytestmark = pytest.mark.django_db


def _message(session: HarnessSession, role: str = "assistant") -> HarnessMessage:
    return HarnessMessageRepository.create(session_id=session.id, role=role)


def _other_session(session: HarnessSession) -> HarnessSession:
    return HarnessSessionRepository.create(
        workspace_id=session.workspace_id, organization_id=session.organization_id
    )


def _fresh(part: HarnessPart) -> HarnessPart:
    return HarnessPart.objects.get(id=part.id)


def test_parts_are_numbered_per_message_with_safe_defaults(harness_session) -> None:
    first, second = _message(harness_session), _message(harness_session)

    created = [Parts.create(message_id=first.id, type="text") for _ in range(3)]
    other = Parts.create(message_id=second.id, type="text")

    assert [part.position for part in created] == [0, 1, 2]
    assert other.position == 0
    stored = _fresh(created[0])
    assert (stored.state, stored.call_id, stored.title, stored.output) == (
        "pending",
        "",
        "",
        "",
    )
    assert (stored.input, stored.meta) == ({}, {})


def test_a_title_longer_than_its_column_is_cut(harness_session) -> None:
    """A model may describe a subagent with its whole task."""
    part = Parts.create(
        message_id=_message(harness_session).id, type="subtask", title="a" * 600
    )
    assert _fresh(part).title == "a" * 512
    Parts.mark_state(part, "completed", title="b" * 600)
    assert _fresh(part).title == "b" * 512


def test_a_tool_part_stores_copies_and_its_display(harness_session) -> None:
    message = _message(harness_session)
    arguments: JsonObject = {"tool": "bash", "command": "ls"}
    meta: JsonObject = {"step": 2}

    part = Parts.create(
        message_id=message.id,
        type="tool",
        state="running",
        call_id="c1",
        title="Bash ls",
        input=arguments,
        meta=meta,
    )
    arguments["command"] = "rm"
    meta["step"] = 9

    stored = _fresh(part)
    assert stored.input == {"tool": "bash", "command": "ls"}
    assert stored.meta == {"step": 2}
    assert stored.display == {"tool": "bash", "summary": "Bash ls", "step": 2}


def test_patch_parts_never_keep_file_contents(harness_session) -> None:
    message = _message(harness_session)
    meta: JsonObject = {"path": "a.py", "old_content": "old", "new_content": "new"}

    created = Parts.create(message_id=message.id, type="patch", meta=meta)
    plain = Parts.create(message_id=message.id, type="tool", meta=dict(meta))

    assert _fresh(created).meta == {"path": "a.py"}
    assert _fresh(plain).meta == meta
    assert Parts.prepare_meta("patch", None) == {}


def test_copy_for_messages_recreates_ordered_parts_on_new_messages(
    harness_session, monkeypatch
) -> None:
    monkeypatch.setattr(parts_module, "FORK_COPY_BATCH_SIZE", 2)
    sources = [_message(harness_session) for _ in range(3)]
    unmapped = _message(harness_session)
    for index, source in enumerate(sources):
        for number in range(3):
            Parts.create(
                message_id=source.id, type="text", output=f"m{index}-p{number}"
            )
    Parts.create(message_id=unmapped.id, type="text", output="not copied")
    fork = _other_session(harness_session)
    targets = [_message(fork) for _ in sources]

    Parts.copy_for_messages(
        {source.id: target.id for source, target in zip(sources, targets, strict=True)}
    )

    for index, target in enumerate(targets):
        copied = HarnessPart.objects.filter(message_id=target.id).order_by("position")
        assert [(part.position, part.output) for part in copied] == [
            (number, f"m{index}-p{number}") for number in range(3)
        ]
    assert HarnessPart.objects.filter(message__session=fork).count() == 9
    assert HarnessPart.objects.filter(output="not copied").count() == 1


def test_copied_parts_drop_links_outside_the_copied_prefix(harness_session) -> None:
    kept, dropped, source = (_message(harness_session) for _ in range(3))
    Parts.create(
        message_id=source.id,
        type="subtask",
        title="Explore",
        meta={"child_session_id": str(uuid.uuid4()), "subtask_id": "t1"},
    )
    Parts.create(
        message_id=source.id,
        type="compaction",
        output="summary",
        meta={"tail_start_id": str(kept.id)},
    )
    Parts.create(
        message_id=source.id,
        type="compaction",
        meta={"tail_start_id": str(dropped.id)},
    )
    Parts.create(
        message_id=source.id, type="compaction", meta={"tail_start_id": "garbage"}
    )
    fork = _other_session(harness_session)
    kept_copy, source_copy = _message(fork), _message(fork)

    Parts.copy_for_messages({kept.id: kept_copy.id, source.id: source_copy.id})

    subtask, kept_tail, dropped_tail, garbage = HarnessPart.objects.filter(
        message_id=source_copy.id
    ).order_by("position")
    assert subtask.meta == {"child_session_id": "", "subtask_id": "t1"}
    assert subtask.display["child_session_id"] == ""
    assert subtask.display["subtask_id"] == "t1"
    assert kept_tail.meta == {"tail_start_id": str(kept_copy.id)}
    assert kept_tail.output == "summary"
    assert dropped_tail.meta == {}
    assert garbage.meta == {}


def test_timeline_rows_read_light_columns_in_order(harness_session) -> None:
    first, second, third = (_message(harness_session) for _ in range(3))
    later = Parts.create(message_id=second.id, type="text", output="second")
    Parts.create(message_id=first.id, type="tool", title="Bash", output="big body")
    Parts.create(message_id=first.id, type="steer", output="steer text")
    Parts.create(message_id=third.id, type="text", output="third")

    rows = Parts.timeline_rows(harness_session.id)

    assert [(row.message_position, row.position, row.type) for row in rows] == [
        (first.position, 0, "tool"),
        (first.position, 1, "steer"),
        (second.position, 0, "text"),
        (third.position, 0, "text"),
    ]
    assert [row.timeline_output for row in rows] == [
        "",
        "steer text",
        "second",
        "third",
    ]
    ranged = Parts.timeline_rows(
        harness_session.id, positions=(second.position, third.position)
    )
    assert [row.timeline_output for row in ranged] == ["second", "third"]
    assert ranged[0].id == later.id
    assert Parts.timeline_rows(_other_session(harness_session).id) == []


def test_a_part_is_read_for_its_own_session_only(harness_session) -> None:
    _message(harness_session)
    message = _message(harness_session)
    part = Parts.create(message_id=message.id, type="text")

    found = Parts.get_for_session(harness_session.id, part.id)

    assert found is not None
    assert found.message_position == message.position
    assert Parts.get_for_session(_other_session(harness_session).id, part.id) is None
    assert Parts.get_by_id(part.id) == part
    assert Parts.get_position(part.id) == 0
    assert Parts.get_by_id(uuid.uuid4()) is None
    assert Parts.get_position(uuid.uuid4()) is None


def test_find_by_call_id_narrows_by_type_and_row(harness_session) -> None:
    message, other = _message(harness_session), _message(harness_session)
    tool = Parts.create(message_id=message.id, type="tool", call_id="c1")
    patch = Parts.create(message_id=message.id, type="patch", call_id="c1")
    Parts.create(message_id=other.id, type="tool", call_id="c2")

    assert Parts.find_by_call_id(message.id, "c1", part_type="patch") == patch
    assert Parts.find_by_call_id(message.id, "c1", part_id=tool.id) == tool
    assert (
        Parts.find_by_call_id(message.id, "c1", part_type="tool", part_id=patch.id)
        is None
    )
    assert Parts.find_by_call_id(message.id, "c2") is None


def test_latest_part_of_a_type(harness_session) -> None:
    message = _message(harness_session)
    Parts.create(message_id=message.id, type="reasoning", output="first")
    newest = Parts.create(message_id=message.id, type="reasoning", output="second")
    Parts.create(message_id=message.id, type="text")

    assert Parts.get_latest_for_message(message.id, part_type="reasoning") == newest
    assert Parts.get_latest_for_message(message.id, part_type="tool") is None


def test_latest_completed_compaction_of_assistant_messages(harness_session) -> None:
    older, newer, excluded = (_message(harness_session) for _ in range(3))
    user = _message(harness_session, role="user")
    Parts.create(message_id=older.id, type="compaction", state="completed", output="a")
    expected = Parts.create(
        message_id=newer.id, type="compaction", state="completed", output="b"
    )
    Parts.create(message_id=newer.id, type="compaction", state="completed")
    Parts.create(message_id=newer.id, type="compaction", state="running", output="c")
    Parts.create(
        message_id=excluded.id, type="compaction", state="completed", output="d"
    )
    Parts.create(message_id=user.id, type="compaction", state="completed", output="e")

    found = Parts.get_latest_completed_compaction(
        harness_session.id, exclude_message_ids={excluded.id}
    )

    assert found is not None
    assert (found.id, found.output) == (expected.id, "b")
    assert found.message_position == newer.position
    assert (
        Parts.get_latest_completed_compaction(
            harness_session.id, exclude_message_ids={older.id, newer.id, excluded.id}
        )
        is None
    )


def test_history_parts_are_grouped_per_message_with_empty_groups(
    harness_session,
) -> None:
    message, empty = _message(harness_session), _message(harness_session)
    tool = Parts.create(message_id=message.id, type="tool", call_id="c1")
    Parts.create(message_id=message.id, type="reasoning")
    text = Parts.create(message_id=message.id, type="text", output="answer")
    steer = Parts.create(message_id=message.id, type="steer")

    grouped = Parts.history_parts_by_message([message.id, empty.id])

    assert grouped == {message.id: [tool, text, steer], empty.id: []}
    assert Parts.list_for_messages([message.id, empty.id]) != []
    assert len(Parts.list_for_messages([message.id])) == 4


def test_open_parts_of_a_message(harness_session) -> None:
    message = _message(harness_session)
    pending = Parts.create(message_id=message.id, type="text")
    running = Parts.create(message_id=message.id, type="tool", state="running")
    Parts.create(message_id=message.id, type="tool", state="completed")
    Parts.create(message_id=message.id, type="tool", state="error")

    assert set(Parts.list_open_for_message(message.id)) == {pending, running}
    assert Parts.list_open_for_message(message.id, types=("text",)) == [pending]


def test_rebinding_a_call_id_keeps_or_replaces_meta(harness_session) -> None:
    message = _message(harness_session)
    part = Parts.create(
        message_id=message.id, type="tool", call_id="tmp", meta={"a": 1}
    )

    Parts.rebind_call_id(part, "real")
    assert (_fresh(part).call_id, _fresh(part).meta) == ("real", {"a": 1})

    Parts.rebind_call_id(part, "real-2", meta={"b": 2})
    assert (_fresh(part).call_id, _fresh(part).meta) == ("real-2", {"b": 2})


def test_set_input_refreshes_the_display(harness_session) -> None:
    message = _message(harness_session)
    part = Parts.create(message_id=message.id, type="tool", title="Run")

    Parts.set_input(part, {"tool": "grep", "pattern": "x"})

    stored = _fresh(part)
    assert stored.input == {"tool": "grep", "pattern": "x"}
    assert stored.display["tool"] == "grep"


def test_stream_deltas_append_output_and_advance_the_summary(harness_session) -> None:
    message = _message(harness_session)
    part = Parts.create(message_id=message.id, type="reasoning")

    Parts.append_output_by_id(part.id, "Planning\nRead ")
    before_empty = _fresh(part).updated_at
    # An empty delta writes nothing.
    Parts.append_output_by_id(part.id, "")
    assert _fresh(part).updated_at == before_empty
    Parts.append_output_by_id(uuid.uuid4(), "lost")
    Parts.append_output_by_id(part.id, "files")

    stored = _fresh(part)
    assert stored.output == "Planning\nRead files"
    assert stored.display["summary"] == "Read files"

    Parts.append_output(stored, "\nDone")
    assert _fresh(part).output == "Planning\nRead files\nDone"
    assert _fresh(part).display["summary"] == "Done"


def test_output_that_could_not_be_stored_is_appended_once(
    harness_session, monkeypatch
) -> None:
    message = _message(harness_session)
    part = Parts.create(message_id=message.id, type="text", output="a ")
    save = Mock(side_effect=OperationalError("server closed the connection"))
    with monkeypatch.context() as outage:
        outage.setattr(HarnessPart, "save", save)
        with pytest.raises(OperationalError):
            Parts.append_output(part, "tail")

    Parts.append_output(part, "tail")

    assert _fresh(part).output == "a tail"


def test_mark_state_updates_given_fields_and_merges_meta(harness_session) -> None:
    message = _message(harness_session)
    part = Parts.create(
        message_id=message.id, type="tool", title="Bash", meta={"step": 1}
    )

    Parts.mark_state(part, "running")
    assert (_fresh(part).state, _fresh(part).title) == ("running", "Bash")

    Parts.mark_state(
        part, "completed", title="Grep x", output="match", meta={"tool": "grep"}
    )

    stored = _fresh(part)
    assert (stored.state, stored.title, stored.output) == (
        "completed",
        "Grep x",
        "match",
    )
    assert stored.meta == {"step": 1, "tool": "grep"}
    assert stored.display == {"tool": "grep", "summary": "Grep x", "step": 1}


def test_mark_state_strips_patch_contents_with_or_without_new_meta(
    harness_session,
) -> None:
    message = _message(harness_session)
    part = Parts.create(message_id=message.id, type="patch", meta={"path": "a"})
    HarnessPart.objects.filter(id=part.id).update(
        meta={"path": "a", "old_content": "x", "new_content": "y"}
    )
    part = _fresh(part)

    Parts.mark_state(part, "running")
    assert _fresh(part).meta == {"path": "a"}

    Parts.mark_state(part, "completed", meta={"new_content": "z", "tool": "edit"})
    assert _fresh(part).meta == {"path": "a", "tool": "edit"}


def test_a_part_with_a_given_id_is_created_once(harness_session) -> None:
    """Repeating the write after a lost connection changes nothing."""
    message, part_id = _message(harness_session), str(uuid.uuid4())
    first = Parts.create(message_id=message.id, type="text", id=part_id, output="a")
    again = Parts.create(message_id=message.id, type="text", id=part_id, output="b")
    assert str(first.id) == part_id
    assert (again.id, again.output, again.position) == (first.id, "a", 0)
    assert HarnessPart.objects.count() == 1

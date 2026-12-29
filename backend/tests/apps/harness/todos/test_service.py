"""Todo replacements are validated and normalized as a whole."""

from __future__ import annotations

import pytest

from apps.harness.models.sessions import HarnessSession
from apps.harness.todos.domain import TodoItem, TodoList
from apps.harness.todos.service import TodoService, TodoValidationError
from tests.support.rendered_logs import SECRET, rendered_logs

pytestmark = pytest.mark.django_db


def _fields(todos: TodoList) -> list[tuple[str, str, str, int]]:
    return [(i.content, i.status, i.priority, i.order) for i in todos.items]


def test_entries_are_trimmed_ordered_and_default_to_medium(
    harness_session: HarnessSession,
):
    stored = TodoService().replace(
        str(harness_session.id),
        [
            TodoItem(content=" b ", status="completed", priority="", order=7),
            TodoItem(content="a", priority="high", order=3),
        ],
    )
    assert _fields(stored) == [
        ("b", "completed", "medium", 0),
        ("a", "pending", "high", 1),
    ]
    assert TodoService().list(str(harness_session.id)) == stored


@pytest.mark.parametrize(
    ("item", "message"),
    [
        (TodoItem(content="\t"), "must not be empty"),
        (TodoItem(content="x", status="done"), "Invalid status 'done'"),
    ],
)
def test_one_invalid_entry_refuses_the_whole_list(
    harness_session: HarnessSession, item, message
):
    service = TodoService()
    service.replace(str(harness_session.id), [TodoItem(content="keep")])
    with pytest.raises(TodoValidationError, match=message):
        service.replace(str(harness_session.id), [TodoItem(content="new"), item])
    assert [i.content for i in service.list(str(harness_session.id)).items] == ["keep"]


def _contents(session: HarnessSession) -> list[str]:
    return [item.content for item in TodoService().list(str(session.id)).items]


def test_a_native_list_replaces_the_stored_one(harness_session: HarnessSession):
    service = TodoService()
    service.replace(str(harness_session.id), [TodoItem(content="old")])
    stored = service.replace_native(
        str(harness_session.id),
        [
            TodoItem(content=" Read ", status="completed"),
            TodoItem(content="Edit", status="in_progress"),
        ],
    )
    assert stored is not None
    assert _fields(stored) == [
        ("Read", "completed", "medium", 0),
        ("Edit", "in_progress", "medium", 1),
    ]
    assert service.list(str(harness_session.id)) == stored


def test_an_empty_native_list_clears_the_stored_one(harness_session: HarnessSession):
    service = TodoService()
    service.replace(str(harness_session.id), [TodoItem(content="done")])
    cleared = service.replace_native(str(harness_session.id), [])
    assert cleared is not None
    assert cleared.items == []
    assert _contents(harness_session) == []


def test_invalid_native_entries_are_logged_and_left_out(
    harness_session: HarnessSession,
):
    with rendered_logs() as logs:
        stored = TodoService().replace_native(
            str(harness_session.id),
            [
                TodoItem(content="Read", status="completed"),
                TodoItem(content=SECRET, status="done"),
                TodoItem(content="  "),
                TodoItem(content="Test"),
            ],
        )
    assert stored is not None
    assert [(item.content, item.order) for item in stored.items] == [
        ("Read", 0),
        ("Test", 1),
    ]
    record = logs.event("native_todo_entries_invalid")
    assert (record["invalid"], record["total"]) == (2, 4)
    assert SECRET not in logs.text


def test_a_native_list_without_a_valid_entry_keeps_the_stored_one(
    harness_session: HarnessSession,
):
    service = TodoService()
    service.replace(str(harness_session.id), [TodoItem(content="keep")])
    invalid = [TodoItem(content="", status="pending")]
    assert service.replace_native(str(harness_session.id), invalid) is None
    assert _contents(harness_session) == ["keep"]

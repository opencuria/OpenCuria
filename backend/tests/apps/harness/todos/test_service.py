"""Todo replacements are validated and normalized as a whole."""

from __future__ import annotations

import pytest

from apps.harness.models.sessions import HarnessSession
from apps.harness.todos.domain import TodoItem
from apps.harness.todos.service import TodoService, TodoValidationError

pytestmark = pytest.mark.django_db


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
    assert [vars(item) for item in stored.items] == [
        {"content": "b", "status": "completed", "priority": "medium", "order": 0},
        {"content": "a", "status": "pending", "priority": "high", "order": 1},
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

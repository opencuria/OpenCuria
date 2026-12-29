"""Clients receive a todo list as the payload of its entries."""

from __future__ import annotations

from apps.harness.todos.domain import TodoItem, TodoList


def test_the_payload_has_every_entry_in_order() -> None:
    todos = TodoList(
        session_id="s",
        items=[
            TodoItem(
                content="Read", status="completed", priority="high", order=0, id="t1"
            ),
            TodoItem(content="Edit", order=1, id="t2"),
        ],
    )
    assert todos.payload() == [
        {
            "id": "t1",
            "content": "Read",
            "status": "completed",
            "priority": "high",
            "order": 0,
        },
        {
            "id": "t2",
            "content": "Edit",
            "status": "pending",
            "priority": "medium",
            "order": 1,
        },
    ]
    assert TodoList(session_id="s").payload() == []

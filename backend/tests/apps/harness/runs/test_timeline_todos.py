"""The run timeline stores the todo lists engines keep with their own tools."""

from __future__ import annotations

from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.db import DatabaseError

from apps.harness.media.tool_media import ToolMediaStore
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.runs.timeline import RunTimeline
from apps.harness.todos.repositories import TodoRepository
from common.generated import realtime_frontend as frontend_events
from tests.apps.harness.support.fakes import FakeAccessor
from tests.apps.harness.support.helpers import stored_todos
from tests.support.rendered_logs import SECRET, rendered_logs

pytestmark = pytest.mark.django_db(transaction=True)


class _Chat:
    """One chat's timeline, recording every event with the list stored by then."""

    def __init__(self, session: HarnessSession) -> None:
        self.session = session
        self.assistant: HarnessMessage = HarnessMessageRepository.create(
            session_id=session.id, role="assistant", content=""
        )
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.stored_when_published: list[list[tuple[str, str]]] = []
        self.timeline = RunTimeline(
            messages=HarnessMessageRepository,
            parts=HarnessPartRepository,
            run_context=lambda key: {},
            emit=self._emit,
            media=ToolMediaStore(lambda _workspace_id: FakeAccessor()),
        )

    async def _emit(self, event: str, data: dict[str, Any], workspace_id: str) -> None:
        self.published.append((event, data))
        self.stored_when_published.append(stored_todos(self.session))

    async def todos(self, *todos: dict[str, Any], native: bool = True) -> None:
        event: dict[str, Any] = {"type": "todo_updated", "step": 2, "todos": [*todos]}
        if native:
            event["native"] = True
        await self.timeline.record(self.session, self.assistant, event)


@pytest.fixture
def chat(harness_session: HarnessSession) -> _Chat:
    return _Chat(harness_session)


async def test_a_native_list_is_stored_before_it_is_published(chat: _Chat) -> None:
    await chat.todos(
        {"content": "Read", "status": "completed"},
        {"content": "Edit", "status": "in_progress"},
    )
    stored = [("Read", "completed"), ("Edit", "in_progress")]
    ((name, payload),) = chat.published
    assert name == frontend_events.HARNESS_TODO_UPDATED
    assert payload["session_id"] == str(chat.session.id)
    assert payload["message_id"] == str(chat.assistant.id)
    assert payload["step"] == 2
    rows = await sync_to_async(TodoRepository.list_for_session)(chat.session.id)
    assert payload["todos"] == [
        {
            "id": str(row.id),
            "content": content,
            "status": status,
            "priority": "medium",
            "order": row.order,
        }
        for row, (content, status) in zip(rows, stored, strict=True)
    ]
    assert chat.stored_when_published == [stored]


async def test_an_empty_native_list_clears_the_stored_one(chat: _Chat) -> None:
    await chat.todos({"content": "Read", "status": "completed"})
    await chat.todos()
    assert chat.published[-1][1]["todos"] == []
    assert stored_todos(chat.session) == []


async def test_a_snapshot_is_published_but_never_stored(chat: _Chat) -> None:
    """A failed read makes an empty snapshot; it must not delete the list."""
    await chat.todos({"content": "keep", "status": "pending"})
    await chat.todos(native=False)
    assert chat.published[-1][1]["todos"] == []
    assert stored_todos(chat.session) == [("keep", "pending")]


async def test_invalid_native_entries_do_not_reach_clients(chat: _Chat) -> None:
    await chat.todos({"content": "Read", "status": "pending"})
    await chat.todos({}, {"content": "Edit", "status": "pending"}, {"content": None})
    assert [todo["content"] for todo in chat.published[-1][1]["todos"]] == ["Edit"]
    await chat.todos({"content": "Test", "status": "done"})
    assert len(chat.published) == 2
    assert stored_todos(chat.session) == [("Edit", "pending")]


async def test_a_list_that_cannot_be_stored_does_not_stop_the_run(
    chat: _Chat, monkeypatch
) -> None:
    await chat.todos({"content": "keep", "status": "pending"})

    def unavailable(*_args: object) -> None:
        raise DatabaseError(f"connection lost: {SECRET}")

    with monkeypatch.context() as broken, rendered_logs() as logs:
        broken.setattr(TodoRepository, "save", unavailable)
        await chat.todos({"content": "lost", "status": "pending"})
    logs.assert_secret_safe("native_todos_not_stored", "DatabaseError")
    assert len(chat.published) == 1
    assert stored_todos(chat.session) == [("keep", "pending")]
    await chat.todos({"content": "next", "status": "pending"})
    assert stored_todos(chat.session) == [("next", "pending")]

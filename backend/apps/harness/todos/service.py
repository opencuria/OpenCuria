"""Todo validation and persistence shared by harness tool adapters."""

from __future__ import annotations

from collections.abc import Sequence

import structlog

from .domain import VALID_STATUSES, TodoItem, TodoList
from .repositories import TodoRepository

log = structlog.get_logger(__name__)


class TodoValidationError(ValueError):
    """A replacement contains an invalid todo entry."""


class TodoService:
    """Validate whole-list replacements before persisting session todos."""

    def __init__(self) -> None:
        self._repository = TodoRepository()

    def list(self, session_id: str) -> TodoList:
        """Return the ordered todo list of a session."""
        return self._repository.list(session_id)

    def replace(self, session_id: str, entries: list[TodoItem]) -> TodoList:
        """Validate and normalize every entry before replacing the stored list."""
        return self._repository.save(session_id, [_normalized(e) for e in entries])

    def replace_native(
        self, session_id: str, entries: Sequence[TodoItem]
    ) -> TodoList | None:
        """Store the list an engine's own todo tool wrote.

        The engine already accepted the list, so nobody can correct it any
        more: invalid entries are logged and left out. An empty list clears the
        stored one; a list without any valid entry keeps it (None).
        """
        items: list[TodoItem] = []
        for entry in entries:
            try:
                items.append(_normalized(entry))
            except TodoValidationError:
                continue
        if len(items) < len(entries):
            log.warning(
                "native_todo_entries_invalid",
                session_id=session_id,
                invalid=len(entries) - len(items),
                total=len(entries),
            )
            if not items:
                return None
        return self._repository.save(session_id, items)


def _normalized(entry: TodoItem) -> TodoItem:
    """Return a valid *entry* trimmed and with a priority."""
    if not entry.content.strip():
        raise TodoValidationError("Todo content must not be empty")
    if entry.status not in VALID_STATUSES:
        raise TodoValidationError(
            f"Invalid status '{entry.status}'; expected one of "
            f"{', '.join(VALID_STATUSES)}"
        )
    return TodoItem(
        content=entry.content.strip(),
        status=entry.status,
        priority=entry.priority or "medium",
    )

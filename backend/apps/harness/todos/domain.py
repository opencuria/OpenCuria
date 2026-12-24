"""Framework-independent session todo records."""

from __future__ import annotations

from dataclasses import dataclass, field

VALID_STATUSES = ("pending", "in_progress", "completed", "cancelled")


@dataclass
class TodoItem:
    """A single todo entry in display order; ``id`` is empty until it is stored."""

    content: str
    status: str = "pending"
    priority: str = "medium"
    order: int = 0
    id: str = ""


@dataclass
class TodoList:
    """All todos of one session."""

    session_id: str
    items: list[TodoItem] = field(default_factory=list[TodoItem])

    def payload(self) -> list[dict[str, str | int]]:
        """Return the entries of a ``todo_updated`` event."""
        return [
            {
                "id": item.id,
                "content": item.content,
                "status": item.status,
                "priority": item.priority,
                "order": item.order,
            }
            for item in self.items
        ]

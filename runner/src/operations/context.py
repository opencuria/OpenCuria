"""Identity of the lifecycle operation that owns the effect being executed."""

from __future__ import annotations

import contextvars

from src.runtime.json_values import JsonObject

#: Binding of the lifecycle operation whose command runs in this context.
active_operation: contextvars.ContextVar[JsonObject | None] = contextvars.ContextVar(
    "lifecycle_operation", default=None
)


def current_operation_id() -> str | None:
    """Return the operation owning this lifecycle effect, when one is active."""
    binding = active_operation.get()
    return None if binding is None else binding.get("operation_id")

"""Callbacks through which an external engine reports a run to the harness."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

#: Receives one root run event.
EmitCallback = Callable[[dict[str, Any]], Awaitable[None]]
#: Persists the engine state of a validated external transcript id.
BindingCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
#: Receives one event of a subagent, keyed by its parent tool call id.
ChildEventCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
#: Receives runner lease ownership (owner fields, phase).
OwnerCallback = Callable[[dict[str, str], str], Awaitable[None]]


@dataclass(frozen=True)
class EngineObservers:
    """The harness callbacks of one engine; absent ones are not called."""

    emit: EmitCallback | None = None
    on_binding: BindingCallback | None = None
    on_child_event: ChildEventCallback | None = None
    on_owner: OwnerCallback | None = None

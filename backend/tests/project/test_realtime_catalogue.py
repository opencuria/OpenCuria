"""The backend handles and sends exactly the events of the realtime contracts.

The catalogues in ``common/generated/realtime_{runner,frontend}.py`` are
generated from ``contracts/realtime``: every runner-to-backend and client event
has one registered handler and nothing else is handled; every event the backend
sends is referenced by its catalogue constant, and no Socket.IO call spells an
event name out.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path
from typing import Any

import socketio

from apps.runners.realtime import sio_server
from apps.runners.realtime.frontend_socket import NAMESPACE, register_frontend_handlers
from apps.runners.repositories.lifecycle import LIFECYCLE_TYPES
from common.generated import realtime_frontend, realtime_runner

BACKEND = Path(__file__).resolve().parents[2]
#: Socket.IO's own connection events, not part of the contracts.
TRANSPORT_EVENTS = {"connect", "disconnect"}
#: Durable lifecycle commands persisted under another name than their event.
PERSISTED_NAMES = {"delete_image_instance": "delete_image"}


def _sources() -> list[tuple[Path, ast.Module]]:
    """Parse every hand-written production module of the backend."""
    skipped = {"tests", "migrations", "generated"}
    return [
        (path, ast.parse(path.read_text(), str(path)))
        for root in ("apps", "common", "config")
        for path in sorted((BACKEND / root).rglob("*.py"))
        if not skipped.intersection(path.relative_to(BACKEND).parts)
    ]


def _referenced_names() -> set[str]:
    """Return every name and attribute production code refers to."""
    names: set[str] = set()
    for _, tree in _sources():
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.alias):
                names.add(node.name)
    return names


def _constants(module: object, events: tuple[str, ...]) -> dict[str, str]:
    """Map the catalogue constant names of *events* to their event names."""
    names = {
        value: key
        for key, value in vars(module).items()
        if key.isupper() and isinstance(value, str)
    }
    return {names[event]: str(event) for event in events}


def _handlers() -> dict[str, dict[str, Callable[..., Any]]]:
    """Register every handler on a fresh server, as config.asgi does."""
    sio = socketio.AsyncServer()
    sio_server._register_event_handlers(sio)
    register_frontend_handlers(sio)
    return sio.handlers


def test_every_runner_event_has_exactly_one_handler() -> None:
    handled = set(_handlers()["/"]) - TRANSPORT_EVENTS

    expected = {
        str(event)
        for event in (
            *realtime_runner.RUNNER_TO_BACKEND,
            *realtime_runner.RUNNER_TO_BACKEND_CALLS,
        )
    }
    assert sorted(handled - expected) == [], "handlers of undeclared events"
    assert sorted(expected - handled) == [], "catalogue events without a handler"


def test_every_client_event_has_exactly_one_handler() -> None:
    handled = set(_handlers()[NAMESPACE]) - TRANSPORT_EVENTS

    expected = {str(event) for event in realtime_frontend.CLIENT_EVENTS}
    assert sorted(handled - expected) == [], "handlers of undeclared events"
    assert sorted(expected - handled) == [], "catalogue events without a handler"


def test_every_backend_event_is_sent_by_its_catalogue_constant() -> None:
    sent = {
        **_constants(
            realtime_runner,
            (
                *realtime_runner.BACKEND_TO_RUNNER,
                *realtime_runner.BACKEND_TO_RUNNER_CALLS,
            ),
        ),
        **_constants(realtime_frontend, realtime_frontend.SERVER_EVENTS),
    }
    referenced = _referenced_names()

    # Durable commands are stored under their task type and resolved back to
    # the catalogue event when they are delivered (services/recovery.py).
    def persisted(event: str) -> bool:
        task = event.removeprefix("task:")
        return event.startswith("task:") and (
            PERSISTED_NAMES.get(task, task) in LIFECYCLE_TYPES
        )

    unsent = [
        event
        for constant, event in sent.items()
        if constant not in referenced and not persisted(event)
    ]
    assert sorted(unsent) == [], "events the backend never sends"


def test_no_socketio_call_spells_an_event_name_out() -> None:
    events = {
        str(event)
        for group in (
            realtime_runner.RUNNER_TO_BACKEND,
            realtime_runner.RUNNER_TO_BACKEND_CALLS,
            realtime_runner.BACKEND_TO_RUNNER,
            realtime_runner.BACKEND_TO_RUNNER_CALLS,
            realtime_frontend.SERVER_EVENTS,
            realtime_frontend.CLIENT_EVENTS,
        )
        for event in group
    }
    senders = {
        *("emit", "call", "on", "_on", "_send", "_call_ack"),
        *("emit_to_frontend", "emit_to_rooms", "emit_to_runner", "call_runner"),
        *("forward_to_frontend", "forward_to_users"),
    }
    literal_events = [
        f"{path.relative_to(BACKEND)}:{node.lineno} {node.args[0].value}"
        for path, tree in _sources()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in senders
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value in events
    ]

    assert literal_events == []

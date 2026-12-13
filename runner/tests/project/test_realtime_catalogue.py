"""The runner handles and emits exactly the events of the realtime contract.

The catalogue in ``src/generated/realtime_runner.py`` is generated from
``contracts/realtime/runner.schema.json``: every backend-to-runner event has a
registered handler and nothing else is handled; every runner-to-backend event
is emitted somewhere and only catalogue constants reach Socket.IO.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from src.config import RunnerSettings
from src.generated import realtime_runner as protocol
from tests.support.interface import FakeWorkspaceService, make_interface

SRC = Path(__file__).resolve().parents[2] / "src"
#: Socket.IO's own connection events, not part of the contract.
TRANSPORT_EVENTS = {"connect", "disconnect", "connect_error"}
#: Methods that send or register an event by name as their first argument.
EVENT_METHODS = {"emit", "call", "on", "_emit", "_emit_checked", "_call_backend"}
EVENT_NAME = re.compile(r"^[a-z_]+:[a-z_]+$")


def _sources() -> list[tuple[Path, ast.Module]]:
    """Parse every hand-written runner module."""
    return [
        (path, ast.parse(path.read_text(), str(path)))
        for path in sorted(SRC.rglob("*.py"))
        if "generated" not in path.relative_to(SRC).parts
    ]


def _constant_names(events: tuple[str, ...]) -> dict[str, str]:
    """Map the catalogue constant names of *events* to their event names."""
    names = {
        value: key
        for key, value in vars(protocol).items()
        if key.isupper() and isinstance(value, str)
    }
    return {names[event]: str(event) for event in events}


def test_every_backend_event_has_exactly_one_registered_handler(tmp_path) -> None:
    interface = make_interface(
        FakeWorkspaceService(), RunnerSettings(state_dir=str(tmp_path))
    )

    handled = set(interface._sio.handlers["/"]) - TRANSPORT_EVENTS

    expected = {
        str(event)
        for event in (*protocol.BACKEND_TO_RUNNER, *protocol.BACKEND_TO_RUNNER_CALLS)
    }
    assert sorted(handled - expected) == [], "handlers of undeclared events"
    assert sorted(expected - handled) == [], "catalogue events without a handler"


def test_every_runner_event_is_emitted_by_its_catalogue_constant() -> None:
    emitted = _constant_names(
        (*protocol.RUNNER_TO_BACKEND, *protocol.RUNNER_TO_BACKEND_CALLS)
    )
    referenced = {
        node.attr
        for _, tree in _sources()
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "protocol"
    }

    assert sorted(set(emitted) - referenced) == [], "events the runner never sends"


def test_no_event_name_is_spelled_out_at_a_socketio_call() -> None:
    literal_events = [
        f"{path.relative_to(SRC)}:{node.lineno} {node.args[0].value}"
        for path, tree in _sources()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in EVENT_METHODS
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
        and EVENT_NAME.match(node.args[0].value)
    ]

    assert literal_events == []


def test_socketio_is_reached_only_through_the_connection_helpers() -> None:
    direct = [
        f"{path.relative_to(SRC)}:{node.lineno}"
        for path, tree in _sources()
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and node.attr in {"emit", "call", "on"}
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "_sio"
        and path.name != "connection.py"
    ]

    assert direct == []

"""Terminal events over Socket.IO: start, input, resize, close, renewal, pump."""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, Mock

import pytest
import socketio
import structlog.testing

from src.config import RunnerSettings
from src.models import WorkspaceInfo
from src.service import WorkspaceService
from tests.support.interface import make_interface
from tests.support.pty import PtyRuntime


@pytest.fixture
def interface(tmp_path):
    runtime = PtyRuntime()
    service = WorkspaceService(runtime, RunnerSettings(state_dir=str(tmp_path)))
    ws = uuid.uuid4()
    service.registry._cache[ws] = WorkspaceInfo(
        workspace_id=ws, instance_id="guest", status="running"
    )
    interface = make_interface(service, RunnerSettings(state_dir=str(tmp_path)))
    interface._sio.emit = AsyncMock()
    interface._sio.connected = True
    yield interface, service, runtime, ws
    for task in interface._running_tasks.values():
        task.cancel()


def _emitted(interface, event: str) -> list[dict[str, object]]:
    return [
        call.args[1]
        for call in interface._sio.emit.await_args_list
        if call.args[0] == event
    ]


async def _start(interface, ws: uuid.UUID) -> str:
    await interface._sio.handlers["/"]["task:start_terminal"](
        {"task_id": "task", "workspace_id": str(ws)}
    )
    (started,) = _emitted(interface, "terminal:started")
    terminal_id = started["terminal_id"]
    assert isinstance(terminal_id, str)
    return terminal_id


async def test_backend_close_stops_reader_and_reports_once(interface) -> None:
    interface, _, _, ws = interface
    terminal_id = await _start(interface, ws)
    reader = interface._running_tasks[f"terminal:{terminal_id}"]

    await interface._sio.handlers["/"]["terminal:close"](
        {"workspace_id": str(ws), "terminal_id": terminal_id}
    )
    await asyncio.gather(reader, return_exceptions=True)

    assert _emitted(interface, "terminal:closed") == [
        {"workspace_id": str(ws), "terminal_id": terminal_id, "reason": "closed"}
    ]
    assert f"terminal:{terminal_id}" not in interface._running_tasks


async def test_shell_exit_reports_exited_once(interface) -> None:
    interface, _, runtime, ws = interface
    terminal_id = await _start(interface, ws)
    reader = interface._running_tasks[f"terminal:{terminal_id}"]

    runtime.events[0][1].closed = True  # The guest ended the shell.
    await asyncio.wait_for(reader, 1)

    assert _emitted(interface, "terminal:closed") == [
        {"workspace_id": str(ws), "terminal_id": terminal_id, "reason": "exited"}
    ]
    assert interface._running_tasks == {}


async def test_renewal_reports_unknown_terminals_closed(interface) -> None:
    """Routes left behind by lost close events are reconciled."""
    interface, service, _, ws = interface
    terminal_id = await _start(interface, ws)

    await interface._sio.handlers["/"]["terminal:renew"](
        {
            "terminals": [
                {"terminal_id": terminal_id, "workspace_id": str(ws)},
                {"terminal_id": "gone", "workspace_id": str(ws)},
                {"terminal_id": "malformed", "workspace_id": "not-a-uuid"},
            ]
        }
    )

    assert _emitted(interface, "terminal:closed") == [
        {"workspace_id": str(ws), "terminal_id": "gone", "reason": "exited"}
    ]
    assert service.terminal_manager.belongs_to(terminal_id, ws)


async def test_input_to_foreign_or_unknown_terminal_is_refused(interface) -> None:
    interface, service, runtime, ws = interface
    terminal_id = await _start(interface, ws)
    other = str(uuid.uuid4())

    await interface._sio.handlers["/"]["terminal:input"](
        {"workspace_id": other, "terminal_id": terminal_id, "data": "bHMK"}
    )
    await interface._sio.handlers["/"]["terminal:input"](
        {"workspace_id": str(ws), "terminal_id": terminal_id, "data": "bHMK"}
    )

    assert runtime.written == [b"ls\n"]
    assert _emitted(interface, "terminal:closed") == [
        {"workspace_id": other, "terminal_id": terminal_id, "reason": "exited"}
    ]
    assert service.terminal_manager.belongs_to(terminal_id, ws)


async def test_expiry_runs_while_backend_is_unreachable(interface) -> None:
    interface, service, _, ws = interface
    terminal_id = await _start(interface, ws)
    interface._sio.connected = False
    interface._sio.emit.reset_mock()
    entry = service.terminal_manager._terminals[terminal_id]
    entry.lease_expires_at = 0

    await service.terminal_manager.expire_terminals()

    assert not service.terminal_manager.belongs_to(terminal_id, ws)
    interface._sio.emit.assert_not_awaited()


def _handler(interface, event: str):
    return interface._sio.handlers["/"][event]


async def test_a_failed_start_reports_a_workspace_error(interface) -> None:
    interface, _, runtime, _ = interface
    unknown = str(uuid.uuid4())
    with structlog.testing.capture_logs() as logs:
        await _handler(interface, "task:start_terminal")(
            {"task_id": "task-1", "workspace_id": unknown}
        )
    [error] = _emitted(interface, "workspace:error")
    assert error["task_id"] == "task-1"
    assert unknown in str(error["error"])
    assert _emitted(interface, "terminal:started") == []
    assert interface._running_tasks == {}
    assert runtime.events == []
    assert "start_terminal_failed" in [e["event"] for e in logs]


async def test_a_terminal_starts_at_the_requested_size(interface) -> None:
    interface, service, _, ws = interface
    start = AsyncMock(return_value="term-1")
    service.terminal_manager.start_terminal = start
    service.terminal_manager.read_terminal = _no_output
    await _handler(interface, "task:start_terminal")(
        {"task_id": "task-1", "workspace_id": str(ws), "cols": 132, "rows": 50}
    )
    start.assert_awaited_once_with(ws, cols=132, rows=50)
    assert _emitted(interface, "terminal:started") == [
        {"task_id": "task-1", "workspace_id": str(ws), "terminal_id": "term-1"}
    ]


async def _no_output(terminal_id: str):
    return
    yield b""


async def test_output_is_pumped_base64_and_dropped_during_an_outage(interface) -> None:
    interface, _, runtime, ws = interface
    terminal_id = await _start(interface, ws)
    reader = interface._running_tasks[f"terminal:{terminal_id}"]
    emit = interface._sio.emit
    sent: list[object] = []

    async def flaky_emit(event, payload):
        if event == "terminal:output" and not sent:
            sent.append(payload)
            raise socketio.exceptions.ConnectionError("not connected")
        await emit(event, payload)

    interface._sio.emit = flaky_emit
    await runtime.output.put(b"lost\n")
    await runtime.output.put(b"ls\xff\n")
    await asyncio.sleep(0.05)
    assert reader.done() is False
    assert _emitted_by(emit, "terminal:output") == [
        {"workspace_id": str(ws), "terminal_id": terminal_id, "data": "bHP/Cg=="}
    ]


def _emitted_by(emit: AsyncMock, event: str) -> list[object]:
    return [call.args[1] for call in emit.await_args_list if call.args[0] == event]


async def test_a_failing_pty_read_closes_the_terminal_once(interface) -> None:
    interface, service, _, ws = interface

    async def broken(terminal_id: str):
        raise OSError("channel lost")
        yield b""

    service.terminal_manager.read_terminal = broken
    with structlog.testing.capture_logs() as logs:
        terminal_id = await _start(interface, ws)
        await asyncio.wait_for(interface._running_tasks[f"terminal:{terminal_id}"], 1)
    assert "pty_read_failed" in [e["event"] for e in logs]
    assert _emitted(interface, "terminal:closed") == [
        {"workspace_id": str(ws), "terminal_id": terminal_id, "reason": "exited"}
    ]
    assert not service.terminal_manager.belongs_to(terminal_id, ws)
    assert interface._running_tasks == {}


async def test_resize_and_close_reach_only_the_owned_terminal(interface) -> None:
    interface, service, _, ws = interface
    terminal_id = await _start(interface, ws)
    resize = AsyncMock()
    service.terminal_manager.resize_terminal = resize
    for event, payload in (
        ("terminal:resize", {"workspace_id": "not-a-uuid", "cols": 80, "rows": 24}),
        ("terminal:close", {"workspace_id": str(uuid.uuid4())}),
    ):
        await _handler(interface, event)({**payload, "terminal_id": terminal_id})
    resize.assert_not_awaited()
    assert [c["reason"] for c in _emitted(interface, "terminal:closed")] == [
        "exited",
        "exited",
    ]
    assert service.terminal_manager.belongs_to(terminal_id, ws)
    owned = {"workspace_id": str(ws), "terminal_id": terminal_id}
    # Off the contract (rows missing): dropped on arrival.
    await _handler(interface, "terminal:resize")({**owned, "cols": 100})
    resize.assert_not_awaited()
    await _handler(interface, "terminal:resize")({**owned, "cols": 100, "rows": 30})
    resize.assert_awaited_once_with(terminal_id, 100, 30)


async def test_undecodable_input_is_logged_not_written(interface) -> None:
    interface, _, runtime, ws = interface
    terminal_id = await _start(interface, ws)
    with structlog.testing.capture_logs() as logs:
        await _handler(interface, "terminal:input")(
            {"workspace_id": str(ws), "terminal_id": terminal_id, "data": "abcde"}
        )
        await _handler(interface, "terminal:input")(
            {"workspace_id": str(ws), "terminal_id": terminal_id}
        )
    assert runtime.written == []
    assert [e["event"] for e in logs] == [
        "terminal_write_failed",
        "realtime_payload_off_contract",
    ]


async def test_a_close_while_disconnected_only_stops_the_pump(interface) -> None:
    interface, _, _, ws = interface
    terminal_id = await _start(interface, ws)
    reader = interface._running_tasks[f"terminal:{terminal_id}"]
    interface._sio.connected = False
    interface._sio.emit.reset_mock()
    await interface._emit_terminal_closed(terminal_id, ws, "detached")
    await asyncio.gather(reader, return_exceptions=True)
    assert reader.cancelled()
    interface._sio.emit.assert_not_awaited()


async def test_a_lease_of_no_workspace_is_skipped_and_logged(interface) -> None:
    interface, service, _, ws = interface
    renew = Mock(return_value=[])
    service.terminal_manager.renew_terminals = renew
    valid = {"terminal_id": "t2", "workspace_id": str(ws)}
    lease = {"terminal_id": "t", "workspace_id": "nope"}
    with structlog.testing.capture_logs() as logs:
        await _handler(interface, "terminal:renew")({"terminals": [lease, valid]})
    assert renew.call_args_list[0].args == ([("t2", ws)],)
    assert [e["event"] for e in logs] == ["terminal_renew_invalid_lease"]


@pytest.mark.parametrize(
    "renewal",
    [None, {}, {"terminals": ["terminal"]}, {"terminals": [{"terminal_id": "t"}]}],
)
async def test_an_off_contract_renewal_is_dropped_on_arrival(
    interface, renewal
) -> None:
    interface, service, _, _ = interface
    renew = Mock(return_value=[])
    service.terminal_manager.renew_terminals = renew
    with structlog.testing.capture_logs() as logs:
        await _handler(interface, "terminal:renew")(renewal)
    renew.assert_not_called()
    assert [e["event"] for e in logs] == ["realtime_payload_off_contract"]


async def test_the_sweep_survives_failures_until_cancelled(interface) -> None:
    interface, service, _, _ = interface
    interface._settings.terminal_sweep_interval = 0
    calls = 0

    async def expire() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("guest gone")
        if calls == 3:
            raise asyncio.CancelledError

    service.terminal_manager.expire_terminals = expire
    with structlog.testing.capture_logs() as logs:
        await asyncio.wait_for(interface._terminal_sweep_loop(), 1)
    assert calls == 3
    assert [e["event"] for e in logs] == ["terminal_sweep_failed"]


async def test_a_failed_cleanup_is_logged_and_the_pump_untracked(interface) -> None:
    interface, service, _, ws = interface
    service.terminal_manager.read_terminal = _no_output
    service.terminal_manager.close_terminal = AsyncMock(side_effect=OSError("gone"))
    with structlog.testing.capture_logs() as logs:
        terminal_id = await _start(interface, ws)
        await asyncio.wait_for(interface._running_tasks[f"terminal:{terminal_id}"], 1)
    assert "terminal_cleanup_failed" in [e["event"] for e in logs]
    assert interface._running_tasks == {}


async def test_an_off_contract_start_answers_its_task_with_an_error(interface) -> None:
    interface, _, runtime, ws = interface
    start = _handler(interface, "task:start_terminal")
    await start({"task_id": "task-1", "workspace_id": str(ws), "cols": "80"})
    await start({"workspace_id": str(ws)})
    await start(["not", "an", "object"])
    assert runtime.events == []
    assert _emitted(interface, "terminal:started") == []
    (error,) = _emitted(interface, "workspace:error")
    assert error["task_id"] == "task-1"
    assert "cols" in str(error["error"])

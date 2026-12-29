"""Registration with version, capabilities and update; the call for an update."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import socketio

from src.config import RunnerSettings
from src.generated import realtime_runner as protocol
from src.interfaces.websocket.interface import WebSocketInterface
from src.realtime import conform
from src.services.self_update import SelfUpdate
from src.versions import Version
from tests.support.interface import FakeWorkspaceService, make_interface


def _write(state_dir: Path, state: str) -> dict[str, str]:
    path = state_dir / "control" / "update.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "state": state, "target": "1.44"}))
    return {"state": state, "target": "1.44"}


def _interface(state_dir: Path) -> tuple[WebSocketInterface, AsyncMock]:
    settings = RunnerSettings(state_dir=str(state_dir))
    interface = make_interface(FakeWorkspaceService(), settings)
    emit = AsyncMock()
    interface._sio.emit = emit
    return interface, emit


def test_the_registration_names_version_capabilities_and_update(
    tmp_path: Path,
) -> None:
    update = _write(tmp_path, "done")
    with patch(
        "src.interfaces.websocket.connection.runner_version",
        return_value=Version(1, 44),
    ):
        interface, _ = _interface(tmp_path)

    registration = conform(protocol.RUNNER_REGISTER, interface._registration())

    assert registration == {
        "status": "ready",
        "inventory_epoch": interface._inventory_epoch,
        "desktop_leases": {"epoch": "runner-desktop-epoch"},
        "version": "1.44",
        # It cannot update itself, so it does not say so.
        "capabilities": ["streams.resume", "requests.replay", "terminals.attach"],
        "update": update,
    }


async def test_each_change_of_an_update_is_reported_once(tmp_path: Path) -> None:
    interface, emit = _interface(tmp_path)
    await interface._report_update()
    emit.assert_not_awaited()

    switching = _write(tmp_path, "switching")
    await interface._report_update()
    await interface._report_update()
    emit.assert_awaited_once_with("runner:update_status", switching)

    # The connection was lost: the next registration carries the outcome.
    failed = _write(tmp_path, "failed")
    emit.side_effect = socketio.exceptions.ConnectionError("not connected")
    with pytest.raises(socketio.exceptions.ConnectionError):
        await interface._report_update()
    assert interface._registration().get("update") == failed


async def test_the_call_for_an_update_is_refused_with_a_reason(tmp_path: Path) -> None:
    interface, _ = _interface(tmp_path)
    update = interface._sio.handlers["/"]["runner:update"]

    refused = await update({"request_id": "r1", "version": "1.44"})
    assert (refused["ok"], "on its host" in refused["error"]) == (False, True)
    off_contract = await update({"request_id": "r1"})
    assert (off_contract["ok"], "version" in off_contract["error"]) == (False, True)


async def test_a_runner_that_can_update_itself_says_so_and_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []
    monkeypatch.setattr(SelfUpdate, "is_possible", lambda _self: True)
    monkeypatch.setattr(
        SelfUpdate, "start", lambda _self, version: started.append(version)
    )
    interface, _ = _interface(tmp_path)

    assert "runner.update" in interface._registration().get("capabilities", [])
    update = interface._sio.handlers["/"]["runner:update"]
    assert await update({"request_id": "r1", "version": "1.44"}) == {"ok": True}
    assert started == ["1.44"]


async def test_an_update_that_ends_like_the_last_one_is_told_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backend waits for it: without a word the card would say "preparing"."""
    monkeypatch.setattr(SelfUpdate, "start", lambda _self, _version: None)
    failed = _write(tmp_path, "failed")
    interface, emit = _interface(tmp_path)
    await interface._report_update()
    emit.assert_not_awaited()

    call = interface._sio.handlers["/"]["runner:update"]
    assert await call({"request_id": "r1", "version": "1.44"}) == {"ok": True}
    await interface._report_update()
    await interface._report_update()

    emit.assert_awaited_once_with("runner:update_status", failed)

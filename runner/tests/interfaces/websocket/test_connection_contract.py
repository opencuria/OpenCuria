"""Reports built from service results leave the runner only when they conform."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import structlog
from pydantic.errors import PydanticSchemaGenerationError
from structlog.typing import EventDict

from src.config import RunnerSettings
from src.generated import realtime_runner as protocol
from src.interfaces.websocket.connection import Connection
from src.interfaces.websocket.interface import WebSocketInterface
from tests.support.interface import FakeWorkspaceService, make_interface
from tests.support.logs import rendered_logs

SAMPLE = {
    "timestamp": "2026-12-08T09:00:00+00:00",
    "cpu_usage_percent": 12.5,
    "ram_used_bytes": 1024,
    "ram_total_bytes": 4096,
    "disk_used_bytes": 8192,
    "disk_total_bytes": 16384,
    "vm_metrics": {},
}
#: A sample whose RAM counter is unknown: the contract has no null for it.
OFF_CONTRACT_SAMPLE = {**SAMPLE, "ram_used_bytes": None}
#: Guest-derived text in a typed field; no part of it may reach a log line.
LEAKED = "sk-live-SECRET-TOKEN-123"


@dataclass(frozen=True)
class _Rig:
    interface: WebSocketInterface
    service: FakeWorkspaceService
    emit: AsyncMock


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[_Rig]:
    """A connected interface whose emits are recorded."""
    service = FakeWorkspaceService()
    interface = make_interface(service, RunnerSettings(state_dir=str(tmp_path)))
    emit = AsyncMock()
    interface._sio.emit = emit
    interface._sio.connected = True
    yield _Rig(interface, service, emit)
    interface._operations.journal.close()


def _off_contract(logs: list[EventDict]) -> list[tuple[object, ...]]:
    return [
        (e["event_name"], e["log_level"], e["exc_info"])
        for e in logs
        if e["event"] == "realtime_payload_off_contract"
    ]


async def test_only_a_conforming_payload_is_sent(rig: _Rig) -> None:
    connection: Connection = rig.interface
    with structlog.testing.capture_logs() as logs:
        refused = await connection._emit_checked(
            protocol.RUNNER_SYSTEM_METRICS, OFF_CONTRACT_SAMPLE
        )
    assert refused is False
    rig.emit.assert_not_awaited()
    assert _off_contract(logs) == [("runner:system_metrics", "error", True)]
    sent = await connection._emit_checked(
        protocol.RUNNER_SYSTEM_METRICS, {**SAMPLE, "host": "undeclared"}
    )
    assert sent is True
    rig.emit.assert_awaited_once_with("runner:system_metrics", SAMPLE)


class _Opaque:
    """A payload type pydantic cannot build a schema for."""


async def test_a_contract_check_that_fails_itself_propagates(rig: _Rig) -> None:
    """Only a refused payload is off-contract; a broken check is no drop."""
    connection: Connection = rig.interface
    broken = protocol.RunnerToBackendEvent[_Opaque]("runner:broken", _Opaque)
    with (
        structlog.testing.capture_logs() as logs,
        pytest.raises(PydanticSchemaGenerationError),
    ):
        await connection._emit_checked(broken, {})
    rig.emit.assert_not_awaited()
    assert _off_contract(logs) == []


async def test_an_off_contract_inventory_is_dropped_and_the_next_scan_sent(
    rig: _Rig,
) -> None:
    scan = {"schema_version": 1, "complete": True, "runtimes": [], "errors": []}
    rig.service.inventory_for_runner.side_effect = [{**scan, "complete": "yes"}, scan]
    with structlog.testing.capture_logs() as logs:
        await rig.interface._send_inventory()
        rig.emit.assert_not_awaited()
        await rig.interface._send_inventory()
    rig.emit.assert_awaited_once_with(
        "runner:inventory",
        {
            **scan,
            "inventory_epoch": rig.interface._inventory_epoch,
            "inventory_sequence": 2,
        },
    )
    assert _off_contract(logs) == [("runner:inventory", "error", True)]


async def test_the_metrics_loop_reports_the_sample_after_an_off_contract_one(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "src.interfaces.websocket.interface.asyncio.sleep",
        AsyncMock(side_effect=[None, None, asyncio.CancelledError()]),
    )
    rig.service.registry.get_vm_metrics = AsyncMock(return_value={})
    collect = AsyncMock(side_effect=[OFF_CONTRACT_SAMPLE, SAMPLE])
    rig.interface._system_metrics.collect = collect
    with structlog.testing.capture_logs() as logs:
        await rig.interface._metrics_loop()
    assert collect.await_count == 2
    rig.emit.assert_awaited_once_with("runner:system_metrics", SAMPLE)
    assert _off_contract(logs) == [("runner:system_metrics", "error", True)]
    events = [e["event"] for e in logs]
    # The dropped sample neither ends the loop nor counts as sent.
    assert "metrics_loop_failed" not in events
    assert events.count("system_metrics_sent") == 1


async def test_an_off_contract_payload_is_logged_without_its_values(rig: _Rig) -> None:
    connection: Connection = rig.interface
    leaked = {**SAMPLE, "ram_used_bytes": LEAKED}
    with rendered_logs() as output:
        refused = await connection._emit_checked(protocol.RUNNER_SYSTEM_METRICS, leaked)

    assert refused is False
    text = output.getvalue()
    assert "realtime_payload_off_contract" in text
    assert "ram_used_bytes" in text
    assert "SECRET-TOKEN" not in text

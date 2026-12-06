"""Host/VM sampling behavior without a QEMU runtime or control transport."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
import uuid
from collections.abc import Coroutine, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import TypeAlias
from unittest.mock import AsyncMock, Mock, call

import pytest

from src.config import RunnerSettings
from src.interfaces.websocket.interface import WebSocketInterface
from src.models import WorkspaceInfo
from src.services.system_metrics import SystemMetricsCollector
from src.services.workspace_registry import WorkspaceRegistry
from tests.support.interface import make_interface
from tests.support.runtime import FakeRuntime


@pytest.fixture
def collector() -> SystemMetricsCollector:
    """Provide a fresh CPU baseline without initializing a control transport."""
    return SystemMetricsCollector(RunnerSettings())


@pytest.mark.parametrize(
    ("samples", "times", "expected"),
    [
        ([(0, 2), (1_000_000_000, 2)], [10, 11], [0.0, 50.0]),
        ([(0, 4), (1_000_000_000, 1)], [10, 11], [0.0, 25.0]),
        ([(0, 0), (1_000_000_000, 0)], [10, 11], [0.0, 100.0]),
        ([(0, 2), (10_000_000_000, 2)], [10, 11], [0.0, 100.0]),
        ([(1_000_000_000, 2), (0, 2)], [10, 11], [0.0, 0.0]),
        ([(0, 2), (1_000_000_000, 2)], [10, 10], [0.0, 0.0]),
        ([(0, 3), (1_000_000_000, 3)], [10, 11], [0.0, 33.3]),
    ],
)
def test_vm_cpu_uses_elapsed_capacity_and_bounds_samples(
    collector: SystemMetricsCollector,
    monkeypatch: pytest.MonkeyPatch,
    samples: list[tuple[int, int]],
    times: list[int],
    expected: list[float],
) -> None:
    """Preserve first-sample, vCPU-change, reset and rounding behavior."""
    monkeypatch.setattr(
        "src.services.system_metrics.time.monotonic", Mock(side_effect=times)
    )
    actual = [
        collector._build_vm_metrics_payload(
            {"ws": {"cpu_time_ns": cpu, "vcpu_count": vcpus}}
        )["ws"]["cpu_usage_percent"]
        for cpu, vcpus in samples
    ]
    assert actual == expected


def test_disappearing_vm_discards_its_previous_cpu_sample(
    collector: SystemMetricsCollector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A workspace returning after absence starts with a fresh CPU baseline."""
    monkeypatch.setattr(
        "src.services.system_metrics.time.monotonic", Mock(side_effect=[1, 2])
    )
    collector._build_vm_metrics_payload({"ws": {"cpu_time_ns": 1_000_000_000}})
    assert collector._build_vm_metrics_payload({}) == {}
    returned = collector._build_vm_metrics_payload(
        {"ws": {"cpu_time_ns": 100_000_000_000}}
    )
    assert returned == {
        "ws": {
            "cpu_usage_percent": 0.0,
            "ram_used_bytes": 0,
            "ram_total_bytes": 0,
            "disk_used_bytes": 0,
            "disk_total_bytes": 0,
        }
    }


class SystemMetricsVmPayloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.collector = SystemMetricsCollector(RunnerSettings())

    def test_forwards_guest_disk_counters_when_reported(self) -> None:
        payload = self.collector._build_vm_metrics_payload(
            {
                "ws-1": {
                    "cpu_time_ns": 0,
                    "vcpu_count": 2,
                    "disk_used_bytes": 3,
                    "disk_total_bytes": 4,
                    "guest_disk_used_bytes": 10,
                    "guest_disk_free_bytes": 20,
                    "guest_disk_total_bytes": 31,
                }
            }
        )

        assert payload["ws-1"]["guest_disk_used_bytes"] == 10
        assert payload["ws-1"]["guest_disk_free_bytes"] == 20
        assert payload["ws-1"]["guest_disk_total_bytes"] == 31
        assert payload["ws-1"]["disk_used_bytes"] == 3

    def test_omits_guest_disk_counters_when_guest_did_not_answer(self) -> None:
        payload = self.collector._build_vm_metrics_payload(
            {"ws-1": {"disk_used_bytes": 3, "disk_total_bytes": 0}}
        )

        assert "guest_disk_used_bytes" not in payload["ws-1"]
        assert payload["ws-1"]["disk_used_bytes"] == 3


class SystemMetricsPathTests(unittest.TestCase):
    def test_storage_root_defaults_to_var_lib_opencuria(self) -> None:
        settings = RunnerSettings(
            qemu_image_cache_dir="/var/lib/opencuria/images",
            qemu_disk_dir="/var/lib/opencuria/disks",
            qemu_snapshot_dir="/var/lib/opencuria/snapshots",
        )
        collector = SystemMetricsCollector(settings)
        assert collector._storage_root_path().as_posix() == "/var/lib/opencuria"

    def test_storage_root_respects_custom_common_base(self) -> None:
        settings = RunnerSettings(
            qemu_image_cache_dir="/mnt/kern-store/images",
            qemu_disk_dir="/mnt/kern-store/disks",
            qemu_snapshot_dir="/mnt/kern-store/snapshots",
        )
        collector = SystemMetricsCollector(settings)
        assert collector._storage_root_path().as_posix() == "/mnt/kern-store"

    def test_resolve_disk_usage_path_falls_back_to_existing_parent(self) -> None:
        with tempfile.TemporaryDirectory() as existing:
            missing = Path(existing, "runner-metrics-test")
            settings = RunnerSettings(
                qemu_image_cache_dir=str(missing / "images"),
                qemu_disk_dir=str(missing / "disks"),
                qemu_snapshot_dir=str(missing / "snapshots"),
            )
            collector = SystemMetricsCollector(settings)
            assert collector._resolve_disk_usage_path() == existing


Usage: TypeAlias = (
    dict[str, int] | Exception | Coroutine[object, object, dict[str, int]] | None
)


class UsageRuntime(FakeRuntime):
    """Runtime double that reports one prepared usage answer per instance."""

    def __init__(self, usage_by_instance: dict[str, Usage]) -> None:
        self.usage_by_instance = usage_by_instance

    async def get_workspace_usage(self, instance_id: str) -> dict[str, int] | None:
        result = self.usage_by_instance[instance_id]
        if isinstance(result, Exception):
            raise result
        if asyncio.iscoroutine(result):
            return await result
        return result


def _registry(
    usage_by_instance: dict[str, Usage],
) -> tuple[WorkspaceRegistry, dict[str, uuid.UUID]]:
    registry = WorkspaceRegistry(runtime=UsageRuntime(usage_by_instance))
    ids: dict[str, uuid.UUID] = {}
    for instance_id in usage_by_instance:
        workspace_id = uuid.uuid4()
        ids[instance_id] = workspace_id
        registry._cache[workspace_id] = WorkspaceInfo(
            workspace_id=workspace_id, instance_id=instance_id, status="running"
        )
    return registry, ids


async def test_vm_metrics_skip_failed_and_unknown_workspaces() -> None:
    registry, ids = _registry(
        {
            "ok": {"disk_used_bytes": 1},
            "missing": None,
            "broken": RuntimeError("libvirt gone"),
        }
    )

    metrics = await registry.get_vm_metrics()

    assert metrics == {str(ids["ok"]): {"disk_used_bytes": 1}}


async def test_vm_metrics_collect_workspaces_concurrently() -> None:
    release = asyncio.Event()
    started: list[str] = []

    async def blocked(name: str) -> dict[str, int]:
        started.append(name)
        if len(started) == 2:
            release.set()
        await release.wait()
        return {"disk_used_bytes": len(name)}

    registry, ids = _registry({"a": blocked("a"), "bb": blocked("bb")})

    metrics = await asyncio.wait_for(registry.get_vm_metrics(), timeout=1)

    assert metrics == {
        str(ids["a"]): {"disk_used_bytes": 1},
        str(ids["bb"]): {"disk_used_bytes": 2},
    }


@pytest.fixture
def interface(tmp_path: Path) -> Iterator[WebSocketInterface]:
    """Provide an isolated metrics owner with a fake runtime and transport."""
    service = SimpleNamespace(
        registry=SimpleNamespace(get_vm_metrics=AsyncMock(return_value={}))
    )
    result = make_interface(service, RunnerSettings(state_dir=str(tmp_path)))
    result._sio.emit = AsyncMock()
    yield result
    result._operations.journal.close()


@dataclass(frozen=True)
class _Mocks:
    """The VM metrics source and the emit of the metrics owner under test."""

    vm_metrics: AsyncMock
    emit: AsyncMock


@pytest.fixture
def mocks(interface: WebSocketInterface) -> _Mocks:
    """Return the mocks the ``interface`` fixture installed."""
    vm_metrics = interface._service.registry.get_vm_metrics
    emit = interface._sio.emit
    assert isinstance(vm_metrics, AsyncMock)
    assert isinstance(emit, AsyncMock)
    return _Mocks(vm_metrics, emit)


async def test_metrics_loop_preserves_wire_payload_and_cpu_warmup(
    interface: WebSocketInterface, mocks: _Mocks, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preserve the exact event payload, cadence and host CPU warmup."""
    now = datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(
        "src.services.system_metrics.datetime",
        SimpleNamespace(now=lambda **kwargs: now),
    )
    cpu = Mock(return_value=42.5)
    monkeypatch.setattr("src.services.system_metrics.psutil.cpu_percent", cpu)
    monkeypatch.setattr(
        "src.services.system_metrics.psutil.virtual_memory",
        Mock(return_value=SimpleNamespace(used=1024, total=4096)),
    )
    disk = Mock(return_value=SimpleNamespace(used=8192, total=16384))
    monkeypatch.setattr("src.services.system_metrics.psutil.disk_usage", disk)
    sleep = AsyncMock(side_effect=[None, asyncio.CancelledError()])
    monkeypatch.setattr("src.interfaces.websocket.interface.asyncio.sleep", sleep)
    interface._sio.connected = True
    mocks.vm_metrics.return_value = {
        "ws": {
            "cpu_time_ns": 2_000_000_000,
            "vcpu_count": 2,
            "ram_used_bytes": "100",
            "ram_total_bytes": 200,
            "disk_used_bytes": 300,
            "disk_total_bytes": 400,
            "guest_disk_used_bytes": 500,
            "guest_disk_free_bytes": 600,
            "guest_disk_total_bytes": 1100,
            "runtime_private_field": "excluded",
        }
    }

    await interface._metrics_loop()

    assert cpu.call_args_list == [call(interval=None), call(1)]
    assert [call.args for call in sleep.await_args_list] == [(60,), (60,)]
    disk.assert_called_once_with(interface._system_metrics.disk_usage_path)
    mocks.vm_metrics.assert_awaited_once_with()
    mocks.emit.assert_awaited_once_with(
        "runner:system_metrics",
        {
            "timestamp": "2026-10-26T12:00:00+00:00",
            "cpu_usage_percent": 42.5,
            "ram_used_bytes": 1024,
            "ram_total_bytes": 4096,
            "disk_used_bytes": 8192,
            "disk_total_bytes": 16384,
            "vm_metrics": {
                "ws": {
                    "cpu_usage_percent": 0.0,
                    "ram_used_bytes": 100,
                    "ram_total_bytes": 200,
                    "disk_used_bytes": 300,
                    "disk_total_bytes": 400,
                    "guest_disk_used_bytes": 500,
                    "guest_disk_free_bytes": 600,
                    "guest_disk_total_bytes": 1100,
                }
            },
        },
    )


async def test_metrics_loop_skips_disconnected_samples(
    interface: WebSocketInterface, mocks: _Mocks, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An offline connection neither samples VMs nor publishes observations."""
    monkeypatch.setattr("src.services.system_metrics.psutil.cpu_percent", Mock())
    monkeypatch.setattr(
        "src.interfaces.websocket.interface.asyncio.sleep",
        AsyncMock(side_effect=[None, asyncio.CancelledError()]),
    )
    await interface._metrics_loop()
    mocks.vm_metrics.assert_not_awaited()
    mocks.emit.assert_not_awaited()


async def test_metrics_loop_recovers_after_collection_failure(
    interface: WebSocketInterface, mocks: _Mocks, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed sample must not end the reporting loop or send a partial event."""
    monkeypatch.setattr(
        "src.services.system_metrics.psutil.cpu_percent", Mock(return_value=1)
    )
    memory = SimpleNamespace(used=1, total=2)
    monkeypatch.setattr(
        "src.services.system_metrics.psutil.virtual_memory", lambda: memory
    )
    monkeypatch.setattr(
        "src.services.system_metrics.psutil.disk_usage", lambda _: memory
    )
    monkeypatch.setattr(
        "src.interfaces.websocket.interface.asyncio.sleep",
        AsyncMock(side_effect=[None, None, asyncio.CancelledError()]),
    )
    interface._sio.connected = True
    mocks.vm_metrics.side_effect = [
        OSError("runtime gone"),
        {},
    ]
    await interface._metrics_loop()
    assert mocks.vm_metrics.await_count == 2
    mocks.emit.assert_awaited_once()
    assert mocks.emit.await_args is not None
    assert mocks.emit.await_args.args[0] == "runner:system_metrics"

"""Workspace lifecycle transitions: their order of effects, refusals and evidence."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass, field
from unittest.mock import AsyncMock

import pytest
import structlog.testing

from src.models import (
    QemuResources,
    WorkspaceCreation,
    WorkspaceCredentials,
    WorkspaceInfo,
    WorkspaceSetup,
)
from src.runtime.base import RuntimeStatus, WorkspaceConfig
from src.runtime.diagnostics import (
    CREDENTIAL_SCRUB_UNVERIFIED,
    IMAGE_UNAVAILABLE,
    INVALID_RESOURCES,
    OperationRejectedError,
)
from src.services.capture_fence import CaptureFence
from src.services.credentials import CredentialManager
from src.services.workspace_lifecycle import LifecycleServices, WorkspaceLifecycle
from src.services.workspace_registry import WorkspaceRegistry
from tests.support.mocks import mocked
from tests.support.runtime import FakeRuntime, add_capabilities, runtime_with

WORKSPACE = uuid.UUID(int=51)
CREDENTIALS = WorkspaceCredentials({"TOKEN": "secret"})
RESOURCES = QemuResources(vcpus=2, memory_mb=4096, disk_size_gb=40)
SIZES = {"qemu_vcpus": 2, "qemu_memory_mb": 4096, "qemu_disk_size_gb": 40}


@dataclass
class Rig:
    """A lifecycle whose runtime and managers record every effect in order."""

    calls: list[str] = field(default_factory=list[str])
    checkpoints: list[tuple[str, bool | None]] = field(
        default_factory=list[tuple[str, bool | None]]
    )
    status: str = "running"

    def __post_init__(self) -> None:
        self.runtime: FakeRuntime = runtime_with(
            create_workspace=self.effect("runtime.create", "guest"),
            stop_workspace=self.effect("runtime.stop"),
            start_workspace=self.effect("runtime.start"),
            remove_workspace=self.effect("runtime.remove"),
            get_workspace_status=AsyncMock(
                side_effect=lambda instance_id: RuntimeStatus(instance_id, self.status)
            ),
            validate_reconfigure=self.effect("runtime.validate"),
            reconfigure_workspace=self.effect("runtime.reconfigure"),
        )
        self.registry = WorkspaceRegistry(runtime=self.runtime)
        self.credentials = CredentialManager()
        self.credentials.inject_workspace_credentials = self.effect("inject", True)
        self.credentials.remove_workspace_credentials = self.effect("scrub")
        self.background = AsyncMock()
        self.background.kill_all_background_processes = self.effect("processes.kill")
        self.background.drop_background_tracking = self.effect("processes.drop", 0)
        self.streams = AsyncMock()
        self.streams.close_workspace_streams = self.effect("streams.close", 0)
        self.streams.confirm_workspace_ended = self.effect("streams.confirm", True)
        self.desktop = AsyncMock()
        self.desktop.release_workspace = self.effect("desktop.release", False)
        self.desktop.workspace_ended = self.effect("desktop.ended")
        self.lifecycle = WorkspaceLifecycle(
            self.registry,
            self.runtime,
            LifecycleServices(
                credentials=self.credentials,
                background=self.background,
                streams=self.streams,
                desktop=self.desktop,
            ),
        )
        self.lifecycle.checkpoint_hook = self.checkpoint

    def effect(self, name: str, result: object = None) -> AsyncMock:
        """An awaited effect that records *name* and answers *result*."""

        def record(*args: object, **kwargs: object) -> object:
            self.calls.append(name)
            return result

        return AsyncMock(side_effect=record)

    async def checkpoint(
        self, workspace_id: uuid.UUID, event: str, *, credentials_present: bool | None
    ) -> None:
        assert workspace_id == WORKSPACE
        self.calls.append(f"checkpoint:{event}")
        self.checkpoints.append((event, credentials_present))

    def cached(
        self, status: str = "running", instance_id: str = "guest"
    ) -> WorkspaceInfo:
        info = WorkspaceInfo(WORKSPACE, instance_id, status, credentials_present=True)
        self.registry.register_new_workspace(info)
        return info


def _creation(image: str | None = "/images/base.qcow2") -> WorkspaceCreation:
    return WorkspaceCreation(
        image, WorkspaceSetup(RESOURCES, CREDENTIALS, guest_os="linux")
    )


async def test_creation_needs_a_base_image_before_any_reservation() -> None:
    rig = Rig()
    with pytest.raises(OperationRejectedError) as refused:
        await rig.lifecycle.create_workspace(WORKSPACE, _creation(image=None))
    assert refused.value.code == IMAGE_UNAVAILABLE
    assert rig.calls == []
    assert rig.registry.find_cached(WORKSPACE) is None


async def test_creation_reserves_injects_and_checkpoints() -> None:
    rig = Rig()
    reserved: list[tuple[WorkspaceInfo | None, str, str]] = []

    async def create(config: WorkspaceConfig) -> str:
        info = rig.registry.find_cached(WORKSPACE)
        assert info is not None
        reserved.append((info, info.status, info.instance_id))
        assert (config.image, config.qemu_vcpus, config.guest_os) == (
            "/images/base.qcow2",
            2,
            "linux",
        )
        rig.calls.append("runtime.create")
        return "guest"

    rig.runtime.create_workspace = create
    assert await rig.lifecycle.create_workspace(WORKSPACE, _creation()) == (
        WORKSPACE,
        True,
    )
    [(reservation, status, instance_id)] = reserved
    assert (status, instance_id) == ("creating", "")
    info = rig.registry.get_cached(WORKSPACE)
    assert info is reservation
    assert (info.instance_id, info.status, info.credentials_present) == (
        "guest",
        "running",
        True,
    )
    assert rig.calls == [
        "runtime.create",
        "checkpoint:injecting",
        "inject",
        "checkpoint:workspace:created",
    ]
    assert rig.checkpoints[-1] == ("workspace:created", True)


async def test_a_refused_creation_leaves_no_reservation() -> None:
    rig = Rig()
    rig.runtime.create_workspace = AsyncMock(
        side_effect=OperationRejectedError(IMAGE_UNAVAILABLE, "no such image")
    )
    with pytest.raises(OperationRejectedError):
        await rig.lifecycle.create_workspace(WORKSPACE, _creation())
    assert rig.registry.find_cached(WORKSPACE) is None
    assert rig.checkpoints == []


async def test_a_failed_creation_keeps_its_entry_for_reconciliation() -> None:
    rig = Rig()
    rig.runtime.create_workspace = AsyncMock(side_effect=OSError("disk full"))
    with pytest.raises(OSError, match="disk full"):
        await rig.lifecycle.create_workspace(WORKSPACE, _creation())
    info = rig.registry.get_cached(WORKSPACE)
    assert (info.status, info.instance_id, info.credentials_present) == (
        "creating",
        "",
        None,
    )


async def test_stop_scrubs_ends_owners_then_confirms_the_end() -> None:
    rig = Rig()
    info = rig.cached()
    assert await rig.lifecycle.stop_workspace(WORKSPACE) is False
    assert rig.calls == [
        "checkpoint:scrubbing",
        "scrub",
        "processes.kill",
        "streams.close",
        "desktop.release",
        "runtime.stop",
        "streams.confirm",
        "desktop.ended",
        "checkpoint:scrubbed",
    ]
    assert rig.checkpoints == [("scrubbing", None), ("scrubbed", False)]
    assert (info.status, info.credentials_present) == ("exited", False)
    evidence = rig.desktop.workspace_ended.await_args
    assert evidence is not None
    assert evidence.args[2].operation == "stop"


async def test_a_failed_scrub_keeps_the_workspace_running() -> None:
    rig = Rig()
    info = rig.cached()
    rig.credentials.remove_workspace_credentials = AsyncMock(
        side_effect=RuntimeError("scrub failed")
    )
    with pytest.raises(RuntimeError, match="scrub failed"):
        await rig.lifecycle.stop_workspace(WORKSPACE)
    assert "runtime.stop" not in rig.calls
    assert (info.status, info.credentials_present) == ("running", None)


async def test_failing_owner_closures_never_skip_the_physical_stop() -> None:
    rig = Rig()
    rig.cached()
    rig.streams.close_workspace_streams = AsyncMock(side_effect=OSError("gone"))
    rig.desktop.release_workspace = AsyncMock(side_effect=RuntimeError("busy"))
    with structlog.testing.capture_logs() as logs:
        await rig.lifecycle.stop_workspace(WORKSPACE)
    assert "runtime.stop" in rig.calls
    unverified = [
        e for e in logs if e["event"] == "workspace_owner_preclose_unverified"
    ]
    assert [(e["reason"], e["log_level"]) for e in unverified] == [
        ("stop", "error"),
        ("stop", "error"),
    ]


async def test_an_unconfirmed_end_is_no_stop() -> None:
    rig = Rig()
    info = rig.cached()
    rig.streams.confirm_workspace_ended = AsyncMock(return_value=None)
    with pytest.raises(RuntimeError, match="physical disposal confirmation failed"):
        await rig.lifecycle.stop_workspace(WORKSPACE)
    assert info.status == "running"
    assert "desktop.ended" not in rig.calls
    assert ("scrubbed", False) not in rig.checkpoints


@pytest.mark.parametrize("status", ["exited", "stopped"])
async def test_a_stopped_guest_is_accepted_only_with_a_scrub_proof(status) -> None:
    rig = Rig(status=status)
    info = rig.cached()
    with pytest.raises(OperationRejectedError) as refused:
        await rig.lifecycle.stop_workspace(WORKSPACE)
    assert refused.value.code == CREDENTIAL_SCRUB_UNVERIFIED
    rig.lifecycle.scrub_proof_hook = AsyncMock(return_value=False)
    with pytest.raises(OperationRejectedError):
        await rig.lifecycle.stop_workspace(WORKSPACE)
    assert info.credentials_present is True
    rig.lifecycle.scrub_proof_hook = AsyncMock(return_value=True)
    assert await rig.lifecycle.stop_workspace(WORKSPACE) is False
    assert (info.status, info.credentials_present) == (status, False)
    assert rig.calls == []


async def test_stop_needs_an_instance_and_a_live_running_guest() -> None:
    rig = Rig(status="paused")
    info = rig.cached(instance_id="")
    with pytest.raises(RuntimeError, match="no instance assigned"):
        await rig.lifecycle.stop_workspace(WORKSPACE)
    info.instance_id = "guest"
    with pytest.raises(RuntimeError, match="unknown or not running"):
        await rig.lifecycle.stop_workspace(WORKSPACE)
    assert info.status == "paused"
    assert rig.calls == []


async def test_resume_refuses_before_revoking_the_scrub_proof() -> None:
    rig = Rig()
    info = rig.cached(status="exited")
    info.credentials_present = False
    for partial in (
        QemuResources(memory_mb=4096, disk_size_gb=40),
        QemuResources(vcpus=2, disk_size_gb=40),
        QemuResources(vcpus=2, memory_mb=4096),
    ):
        with pytest.raises(OperationRejectedError) as refused:
            await rig.lifecycle.resume_workspace(WORKSPACE, partial, CREDENTIALS)
        assert refused.value.code == INVALID_RESOURCES
    rig.runtime.validate_reconfigure = AsyncMock(
        side_effect=OperationRejectedError(INVALID_RESOURCES, "too large")
    )
    with pytest.raises(OperationRejectedError, match="too large"):
        await rig.lifecycle.resume_workspace(WORKSPACE, RESOURCES, CREDENTIALS)
    assert rig.calls == []
    assert (info.status, info.credentials_present) == ("exited", False)


async def test_resume_reconfigures_starts_and_injects() -> None:
    rig = Rig()
    info = rig.cached(status="exited")
    assert await rig.lifecycle.resume_workspace(WORKSPACE, RESOURCES, CREDENTIALS)
    assert rig.calls == [
        "runtime.validate",
        "checkpoint:injecting",
        "runtime.reconfigure",
        "runtime.start",
        "checkpoint:injecting",
        "inject",
        "checkpoint:workspace:resumed",
    ]
    assert mocked(rig.runtime.reconfigure_workspace).call_args.kwargs == {
        **SIZES,
        "restart": False,
    }
    assert (info.status, info.credentials_present) == ("running", True)
    assert rig.checkpoints[-1] == ("workspace:resumed", True)


async def test_credentials_are_replaced_on_a_running_workspace() -> None:
    rig = Rig()
    info = rig.cached()
    rig.credentials.inject_workspace_credentials = rig.effect("inject", False)
    assert await rig.lifecycle.inject_credentials(WORKSPACE, CREDENTIALS) is False
    assert rig.checkpoints == [
        ("injecting", None),
        ("workspace:credentials_injected", False),
    ]
    assert info.credentials_present is False
    info.instance_id = ""
    with pytest.raises(RuntimeError, match="no instance assigned"):
        await rig.lifecycle.inject_credentials(WORKSPACE, CREDENTIALS)


async def test_a_resource_change_closes_streams_and_forgets_processes() -> None:
    rig = Rig()
    info = rig.cached(status="starting")
    await rig.lifecycle.update_workspace_resources(WORKSPACE, **SIZES)
    assert rig.calls == [
        "runtime.validate",
        "streams.close",
        "runtime.reconfigure",
        "processes.drop",
    ]
    assert mocked(rig.runtime.reconfigure_workspace).call_args.kwargs["restart"] is True
    assert info.status == "running"
    refused = Rig()
    refused.cached()
    refused.runtime.validate_reconfigure = AsyncMock(
        side_effect=OperationRejectedError(INVALID_RESOURCES, "too large")
    )
    with pytest.raises(OperationRejectedError):
        await refused.lifecycle.update_workspace_resources(WORKSPACE, **SIZES)
    assert refused.calls == []


async def test_remove_disposes_the_exact_guest_before_forgetting_it() -> None:
    rig = Rig()
    rig.cached()
    await rig.lifecycle.remove_workspace(WORKSPACE)
    assert rig.calls == [
        "processes.kill",
        "streams.close",
        "desktop.release",
        "runtime.remove",
        "streams.confirm",
        "desktop.ended",
    ]
    assert rig.registry.find_cached(WORKSPACE) is None
    failing = Rig()
    failing.cached()
    failing.runtime.remove_workspace = AsyncMock(side_effect=OSError("libvirt"))
    with pytest.raises(OSError, match="libvirt"):
        await failing.lifecycle.remove_workspace(WORKSPACE)
    assert "streams.confirm" not in failing.calls
    assert failing.registry.find_cached(WORKSPACE) is not None


@pytest.mark.parametrize("cached", [False, True])
async def test_remove_recovers_the_instance_of_a_partial_allocation(cached) -> None:
    rig = Rig()
    if cached:
        rig.cached(status="creating", instance_id="")
    rig.lifecycle.partial_workspace_identity = AsyncMock(return_value="partial-guest")
    await rig.lifecycle.remove_workspace(WORKSPACE)
    mocked(rig.runtime.remove_workspace).assert_awaited_once_with("partial-guest")
    confirmed = rig.streams.confirm_workspace_ended.await_args
    assert confirmed is not None
    assert confirmed.args == (WORKSPACE, "partial-guest")
    assert rig.registry.find_cached(WORKSPACE) is None


async def test_remove_without_identity_needs_proven_absence() -> None:
    rig = Rig()
    rig.lifecycle.partial_workspace_identity = AsyncMock(return_value=None)
    with pytest.raises(RuntimeError, match="requires physical registry identity"):
        await rig.lifecycle.remove_workspace(WORKSPACE)
    removed = AsyncMock(return_value=False)
    add_capabilities(rig.runtime, workspace_removed=removed)
    with pytest.raises(RuntimeError, match="requires physical registry identity"):
        await rig.lifecycle.remove_workspace(WORKSPACE)
    assert rig.calls == []
    removed.return_value = True
    await rig.lifecycle.remove_workspace(WORKSPACE)
    removed.assert_awaited_with(str(WORKSPACE))
    assert rig.calls == ["streams.confirm", "desktop.ended"]
    ended = rig.desktop.workspace_ended.await_args
    assert ended is not None
    assert ended.args[1] == str(WORKSPACE)
    assert rig.registry.find_cached(WORKSPACE) is None


async def test_transitions_run_inside_the_lifecycle_and_respect_a_capture() -> None:
    rig = Rig()
    rig.cached()
    fence = CaptureFence(rig.registry)
    rig.lifecycle.capture_fence = fence
    marks: list[bool] = []

    async def inject(*args: object, **kwargs: object) -> bool:
        marks.append(rig.registry.lifecycle_mark(WORKSPACE).active)
        return True

    rig.credentials.inject_workspace_credentials = inject
    await rig.lifecycle.inject_credentials(WORKSPACE, CREDENTIALS)
    assert marks == [True]
    epoch = rig.registry.lifecycle_mark(WORKSPACE).epoch
    async with fence.capture(WORKSPACE):
        with pytest.raises(RuntimeError, match="capturing image"):
            await rig.lifecycle.inject_credentials(WORKSPACE, CREDENTIALS)
    assert rig.registry.lifecycle_mark(WORKSPACE).epoch == epoch
    assert marks == [True]


async def test_live_work_that_waits_for_a_credential_sync_goes_on_after_it() -> None:
    """A stop makes the same work stale: its process ended with the guest."""
    rig = Rig()
    rig.cached()
    fence = CaptureFence(rig.registry)
    rig.lifecycle.capture_fence = fence
    entered, release = asyncio.Event(), asyncio.Event()

    async def effect(*args: object, **kwargs: object) -> bool:
        entered.set()
        await release.wait()
        return True

    async def read_a_stream() -> str:
        async with fence.interaction(WORKSPACE):
            return "read"

    async def read_during(operation: Awaitable[bool]) -> str:
        entered.clear()
        release.clear()
        running = asyncio.ensure_future(operation)
        await entered.wait()
        reading = asyncio.create_task(read_a_stream())
        await asyncio.sleep(0)
        assert not reading.done()
        release.set()
        await running
        return await asyncio.wait_for(reading, 1)

    rig.credentials.inject_workspace_credentials = effect
    synced = rig.lifecycle.inject_credentials(WORKSPACE, CREDENTIALS)
    assert await read_during(synced) == "read"
    rig.streams.close_workspace_streams = effect
    with pytest.raises(RuntimeError, match="lifecycle changed while waiting"):
        await read_during(rig.lifecycle.stop_workspace(WORKSPACE))

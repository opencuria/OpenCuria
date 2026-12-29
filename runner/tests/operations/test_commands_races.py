"""Deterministic inventory/lifecycle interleavings using real service + handlers."""

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from typing_extensions import override

from src.config import RunnerSettings
from src.interfaces.websocket.interface import WebSocketInterface
from src.models import (
    QemuResources,
    WorkspaceCreation,
    WorkspaceCredentials,
    WorkspaceInfo,
    WorkspaceSetup,
)
from src.operations.commands import LifecycleCommands
from src.operations.evidence import WorkspaceEvidence
from src.runtime.base import (
    RuntimeInventory,
    RuntimeStatus,
    RuntimeWorkspaceInfo,
    StorageResource,
    WorkspaceConfig,
)
from src.runtime.diagnostics import OperationRejectedError
from src.service import WorkspaceService
from tests.support.interface import make_interface
from tests.support.runtime import FakeRuntime, add_capabilities


class BarrierRuntime(FakeRuntime):
    def __init__(self, workspace_id: uuid.UUID) -> None:
        self.workspace_id = workspace_id
        self.instance_id = "original"
        self.state = "stopped"
        self.exists = True
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.scan_entered = asyncio.Event()
        self.scan_release = asyncio.Event()
        self.hold_scan = False
        self.scrubs = []

    @override
    async def list_workspaces(self) -> list[RuntimeWorkspaceInfo]:
        snapshot = (
            [
                RuntimeWorkspaceInfo(
                    workspace_id=str(self.workspace_id),
                    instance_id=self.instance_id,
                    status=self.state,
                    name="guest",
                )
            ]
            if self.exists
            else []
        )
        if self.hold_scan:
            self.scan_entered.set()
            await self.scan_release.wait()
        return snapshot

    @override
    async def get_workspace_status(self, instance_id: str) -> RuntimeStatus:
        assert instance_id == self.instance_id
        return RuntimeStatus(instance_id, self.state)

    async def workspace_incarnation(
        self, workspace_id: str
    ) -> tuple[dict[str, object], str]:
        return (
            {"instance_id": self.instance_id, "metadata": {"disk": "exact"}},
            self.state,
        )

    @override
    async def reconfigure_workspace(
        self,
        instance_id: str,
        *,
        qemu_vcpus: int,
        qemu_memory_mb: int,
        qemu_disk_size_gb: int,
        restart: bool,
    ) -> None:
        pass

    @override
    async def start_workspace(self, instance_id: str) -> None:
        self.entered.set()
        await self.release.wait()
        self.state = "running"

    @override
    async def stop_workspace(self, instance_id: str) -> None:
        self.entered.set()
        await self.release.wait()
        self.state = "stopped"

    @override
    async def create_workspace(self, config: WorkspaceConfig | None) -> str:
        self.entered.set()
        await self.release.wait()
        self.exists = True
        self.state = "running"
        return self.instance_id

    @override
    async def create_workspace_from_image_instance(
        self, image_ref: str, config: WorkspaceConfig
    ) -> str:
        return await self.create_workspace(None)

    @override
    async def exec_command_wait(
        self,
        instance_id: str,
        command: list[str],
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str]:
        # Real credential manager scrub path, not lifecycle-hook bypass.
        assert self.state == "running"
        self.scrubs.append(instance_id)
        return 0, ""


def _evidence(interface: WebSocketInterface) -> WorkspaceEvidence:
    """Return the evidence the interface's lifecycle commands record."""
    commands = interface._operations.commands
    assert isinstance(commands, LifecycleCommands)
    return commands._evidence


def setup(tmp_path):
    ws_id = uuid.uuid4()
    runtime = BarrierRuntime(ws_id)
    settings = RunnerSettings(state_dir=str(tmp_path))
    service = WorkspaceService(runtime, settings)
    service.registry._cache[ws_id] = WorkspaceInfo(
        ws_id,
        runtime.instance_id,
        "stopped",
    )
    interface = make_interface(service, settings)
    interface._operations.emit = AsyncMock()
    return ws_id, runtime, service, interface


def command(ws_id, task_id):
    return {
        "task_id": task_id,
        "operation_id": task_id,
        "attempt": 1,
        "workspace_id": str(ws_id),
        "runner_id": "runner",
        "target": "workspace",
        "qemu_vcpus": 1,
        "qemu_memory_mb": 512,
        "qemu_disk_size_gb": 10,
    }


@pytest.mark.parametrize("operation", ["resume", "stop", "create"])
async def test_sync_during_real_handler_and_immediate_next_stop(tmp_path, operation):
    ws_id, runtime, service, interface = setup(tmp_path)
    if operation == "stop":
        runtime.state = "running"
        service.registry._cache[ws_id].status = "running"
    if operation == "create":
        runtime.exists = False
        service.registry._cache.clear()
    data = command(ws_id, operation)
    if operation == "create":
        data.update(base_image_path="/managed/base.qcow2")
    task = asyncio.create_task(
        interface._sio.handlers["/"][f"task:{operation}_workspace"](data)
    )
    await asyncio.wait_for(runtime.entered.wait(), 3)
    canonical = service.registry.get_cached(ws_id)
    await service.registry.sync_from_runtime()
    assert service.registry.get_cached(ws_id) is canonical
    runtime.release.set()
    await asyncio.wait_for(task, 3)
    assert (
        interface._operations.journal.pending(operation)[0][0]
        == {
            "resume": "workspace:resumed",
            "stop": "workspace:stopped",
            "create": "workspace:created",
        }[operation]
    )
    assert service.registry.get_cached(ws_id) is canonical
    assert canonical.status == ("exited" if operation == "stop" else "running")
    assert canonical.credentials_present is False
    await interface._sio.handlers["/"]["task:stop_workspace"](
        command(ws_id, "next-stop")
    )
    assert (
        interface._operations.journal.pending("next-stop")[0][0] == "workspace:stopped"
    )
    assert runtime.state == "stopped"
    interface._operations.journal.close()


@pytest.mark.parametrize("operation", ["resume", "stop", "create"])
async def test_snapshot_started_before_operation_cannot_overwrite_completion(
    tmp_path, operation
):
    ws_id, runtime, service, interface = setup(tmp_path)
    if operation == "stop":
        runtime.state = "running"
        service.registry._cache[ws_id].status = "running"
    if operation == "create":
        runtime.exists = False
        service.registry._cache.clear()
    runtime.hold_scan = True
    refresh = asyncio.create_task(service.registry.sync_from_runtime())
    await runtime.scan_entered.wait()
    runtime.release.set()
    if operation == "create":
        await service.lifecycle.create_workspace(
            ws_id, WorkspaceCreation(base_image_path="/base")
        )
    elif operation == "resume":
        await service.lifecycle.resume_workspace(
            ws_id, QemuResources(1, 512, 10), WorkspaceCredentials()
        )
    else:
        await service.lifecycle.stop_workspace(ws_id)
    canonical = service.registry.get_cached(ws_id)
    runtime.scan_release.set()
    await refresh
    assert service.registry.get_cached(ws_id) is canonical
    assert canonical.status == ("exited" if operation == "stop" else "running")
    await service.lifecycle.stop_workspace(ws_id)
    interface._operations.journal.close()


async def test_same_instance_merge_preserves_credentials_different_instance_does_not(
    tmp_path,
):
    ws_id, runtime, service, interface = setup(tmp_path)
    canonical = service.registry.get_cached(ws_id)
    canonical.credentials_present = False
    await _evidence(interface).checkpoint(ws_id, "scrubbed", credentials_present=False)
    await service.registry.sync_from_runtime()
    assert service.registry.get_cached(ws_id) is canonical
    assert canonical.credentials_present is False
    runtime.instance_id = "replacement"
    await service.registry.sync_from_runtime()
    assert service.registry.get_cached(ws_id) is not canonical
    assert service.registry.get_cached(ws_id).credentials_present is None
    assert not await _evidence(interface).scrub_proof(ws_id)
    with pytest.raises(RuntimeError, match="no exact scrub proof"):
        await service.lifecycle.stop_workspace(ws_id)
    interface._operations.journal.close()


async def test_live_running_status_overrides_stale_stopped_cache(tmp_path):
    ws_id, runtime, service, interface = setup(tmp_path)
    runtime.state = "running"
    runtime.release.set()
    await service.lifecycle.stop_workspace(ws_id)
    assert runtime.scrubs
    assert runtime.state == "stopped"
    interface._operations.journal.close()


async def test_failed_live_observation_never_scrubs_or_stops(tmp_path):
    ws_id, runtime, service, interface = setup(tmp_path)
    canonical = service.registry.get_cached(ws_id)
    runtime.get_workspace_status = AsyncMock(side_effect=OSError("unreachable"))
    await interface._sio.handlers["/"]["task:stop_workspace"](command(ws_id, "failed"))
    event, result = interface._operations.journal.pending("failed")[0]
    assert event == "workspace:error"
    # Catching the failure proves execution finished, not credential cleanliness.
    # Fresh incarnation evidence reports status but supplies no scrub checkpoint.
    assert result["outcome_known"] is False
    assert result["execution_finished"] is True
    assert result["observed_status"] == "stopped"
    assert "credentials_present" not in result
    assert "preserved" in result["error"]
    assert not runtime.scrubs
    assert not runtime.entered.is_set()
    assert service.registry.get_cached(ws_id) is canonical
    assert canonical.status == "stopped"
    assert canonical.credentials_present is None
    assert (
        interface._operations.journal.proof(
            str(ws_id), (await runtime.workspace_incarnation(str(ws_id)))[0]
        )
        is None
    )
    assert not service.registry._active
    assert not interface._operations.running
    interface._operations.journal.close()


async def test_clone_preserves_creating_entry_and_identity_during_inventory(tmp_path):
    ws_id, runtime, service, interface = setup(tmp_path)
    runtime.exists = False
    service.registry._cache.clear()
    task = asyncio.create_task(
        service.images.create_workspace_from_image_instance(
            "base", ws_id, WorkspaceSetup()
        )
    )
    await runtime.entered.wait()
    canonical = service.registry.get_cached(ws_id)
    assert canonical.status == "creating"
    await service.registry.sync_from_runtime()
    assert service.registry.get_cached(ws_id) is canonical
    runtime.release.set()
    await task
    assert service.registry.get_cached(ws_id) is canonical
    assert canonical.status == "running"
    assert canonical.credentials_present is False
    await service.lifecycle.stop_workspace(ws_id)
    interface._operations.journal.close()


async def test_failed_refresh_and_failed_resume_keep_unknown_credentials(tmp_path):
    ws_id, runtime, service, interface = setup(tmp_path)
    canonical = service.registry.get_cached(ws_id)
    runtime.list_workspaces = AsyncMock(side_effect=OSError("inventory unavailable"))
    with pytest.raises(OSError, match="inventory unavailable"):
        await service.registry.sync_from_runtime()
    assert service.registry.get_cached(ws_id) is canonical
    canonical.credentials_present = False
    runtime.start_workspace = AsyncMock(side_effect=OSError("boot uncertain"))
    with pytest.raises(OSError, match="boot uncertain"):
        await service.lifecycle.resume_workspace(
            ws_id, QemuResources(1, 512, 10), WorkspaceCredentials()
        )
    assert canonical.credentials_present is None
    assert ws_id not in service.registry._active
    interface._operations.journal.close()


async def test_incomplete_create_failure_is_preserved_for_recovery(tmp_path):
    ws_id, runtime, service, interface = setup(tmp_path)
    service.registry._cache.clear()
    runtime.exists = False
    runtime.create_workspace = AsyncMock(side_effect=OSError("creation uncertain"))
    with pytest.raises(OSError, match="creation uncertain"):
        await service.lifecycle.create_workspace(
            ws_id, WorkspaceCreation(base_image_path="/base")
        )
    await service.registry.sync_from_runtime()
    assert service.registry.get_cached(ws_id).status == "creating"
    assert service.registry.get_cached(ws_id).credentials_present is None
    interface._operations.journal.close()


@pytest.mark.parametrize("creation", ["base", "image_instance"])
async def test_duplicate_create_preserves_existing_physical_registry_identity(
    tmp_path, creation
):
    ws_id, runtime, service, interface = setup(tmp_path)
    canonical = service.registry.get_cached(ws_id)
    canonical.credentials_present = False
    runtime.create_workspace = AsyncMock()
    runtime.create_workspace_from_image_instance = AsyncMock()
    try:
        create = (
            service.lifecycle.create_workspace(
                ws_id, WorkspaceCreation(base_image_path="/managed/base.qcow2")
            )
            if creation == "base"
            else service.images.create_workspace_from_image_instance(
                "base", ws_id, WorkspaceSetup()
            )
        )
        with pytest.raises(OperationRejectedError, match="already exists"):
            await create
        assert service.registry.get_cached(ws_id) is canonical
        assert canonical.instance_id == runtime.instance_id
        assert canonical.credentials_present is False
        runtime.create_workspace.assert_not_awaited()
        runtime.create_workspace_from_image_instance.assert_not_awaited()
    finally:
        interface._operations.journal.close()


@pytest.mark.parametrize("fails", [False, True])
async def test_credential_replacement_updates_presence_and_invalidates_old_proof(
    tmp_path, fails
):
    ws_id, runtime, service, interface = setup(tmp_path)
    runtime.state = "running"
    canonical = service.registry.get_cached(ws_id)
    canonical.status = "running"
    canonical.credentials_present = False
    await _evidence(interface).checkpoint(
        ws_id, "workspace:created", credentials_present=False
    )
    incarnation = (await runtime.workspace_incarnation(str(ws_id)))[0]

    async def inject(*args):
        assert canonical.credentials_present is None
        assert interface._operations.journal.proof(str(ws_id), incarnation) is None
        if fails:
            raise OSError("partial injection")
        return True

    service.credentials.inject_workspace_credentials = AsyncMock(side_effect=inject)
    try:
        if fails:
            with pytest.raises(OSError, match="partial injection"):
                await service.lifecycle.inject_credentials(
                    ws_id, WorkspaceCredentials({"A": "B"})
                )
            assert canonical.credentials_present is None
            assert interface._operations.journal.proof(str(ws_id), incarnation) is None
        else:
            assert await service.lifecycle.inject_credentials(
                ws_id, WorkspaceCredentials({"A": "B"})
            )
            assert canonical.credentials_present is True
            proof = interface._operations.journal.proof(str(ws_id), incarnation)
            assert proof is not None
            assert proof["credentials_present"] is True
            assert proof["event"] == "workspace:credentials_injected"
    finally:
        interface._operations.journal.close()


async def test_partial_scrub_revokes_running_proof_before_any_credential_write(
    tmp_path,
):
    ws_id, runtime, service, interface = setup(tmp_path)
    runtime.state = "running"
    canonical = service.registry.get_cached(ws_id)
    canonical.status = "running"
    canonical.credentials_present = True
    await _evidence(interface).checkpoint(
        ws_id, "workspace:created", credentials_present=True
    )
    incarnation = (await runtime.workspace_incarnation(str(ws_id)))[0]

    async def scrub(*args):
        assert canonical.credentials_present is None
        assert interface._operations.journal.proof(str(ws_id), incarnation) is None
        raise OSError("partial scrub")

    service.credentials.remove_workspace_credentials = AsyncMock(side_effect=scrub)
    try:
        with pytest.raises(OSError, match="partial scrub"):
            await service.lifecycle.stop_workspace(ws_id)
        assert canonical.credentials_present is None
        assert interface._operations.journal.proof(str(ws_id), incarnation) is None
    finally:
        interface._operations.journal.close()


@pytest.mark.parametrize("removed", [False, True, OSError("inventory failed")])
async def test_missing_workspace_removal_requires_complete_physical_absence(
    tmp_path, removed
):
    ws_id, runtime, service, interface = setup(tmp_path)
    service.registry._cache.clear()
    removal = AsyncMock(
        side_effect=removed if isinstance(removed, Exception) else None,
        return_value=removed,
    )
    add_capabilities(runtime, workspace_removed=removal)
    runtime.remove_workspace = AsyncMock()
    confirm = AsyncMock()
    service.lifecycle._confirm_workspace_ended = confirm
    try:
        if removed is True:
            await service.lifecycle.remove_workspace(ws_id)
            assert confirm.await_args is not None
            evidence = confirm.await_args.args[0]
            assert evidence.instance_id == str(ws_id)
            assert not service.registry.workspace_exists(ws_id)
        else:
            with pytest.raises((OSError, RuntimeError)):
                await service.lifecycle.remove_workspace(ws_id)
            confirm.assert_not_awaited()
        runtime.remove_workspace.assert_not_awaited()
        removal.assert_awaited_once_with(str(ws_id))
    finally:
        interface._operations.journal.close()


@pytest.mark.parametrize("probe", ["incarnation", "inventory"])
async def test_stale_running_observation_cannot_revoke_new_stop_checkpoint(
    tmp_path, probe
):
    ws_id, runtime, service, interface = setup(tmp_path)
    runtime.state = "running"
    service.registry.get_cached(ws_id).status = "running"
    runtime.release.set()
    entered, release = asyncio.Event(), asyncio.Event()
    source = runtime.workspace_incarnation
    calls = 0

    async def incarnation(workspace_id):
        nonlocal calls
        snapshot = await source(workspace_id)
        calls += 1
        if calls == 1:
            entered.set()
            await release.wait()
        return snapshot

    async def inventory():
        snapshot = RuntimeInventory(
            complete=True,
            resources=[
                StorageResource(
                    "guest",
                    "workspace",
                    True,
                    state=runtime.state,
                    metadata={"workspace_id": str(ws_id)},
                )
            ],
        )
        entered.set()
        await release.wait()
        return snapshot

    if probe == "incarnation":
        runtime.workspace_incarnation = incarnation
        pending = asyncio.create_task(service.workspace_incarnation(str(ws_id)))
    else:
        runtime.inventory = inventory
        pending = asyncio.create_task(service.inventory_for_runner())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await service.lifecycle.stop_workspace(ws_id)
        stopped_incarnation = (await source(str(ws_id)))[0]
        assert interface._operations.journal.proof(str(ws_id), stopped_incarnation)
        release.set()
        await pending
        proof = interface._operations.journal.proof(str(ws_id), stopped_incarnation)
        assert proof is not None
        assert proof["state"] == "stopped"
        assert proof["credentials_present"] is False
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
        interface._operations.journal.close()


@pytest.mark.parametrize("change", ["unchanged", "removed", "replaced", "lifecycle"])
async def test_credential_presence_adopts_proofs_only_for_unchanged_entries(
    tmp_path, change
):
    """Changes during the probe must not abort refresh or update stale entries."""
    ws_id, runtime, service, interface = setup(tmp_path)
    runtime.state = "running"
    previous = service.registry.get_cached(ws_id)
    previous.status = "running"
    source = runtime.workspace_incarnation
    interface._operations.journal.checkpoint(
        str(ws_id),
        (await source(str(ws_id)))[0],
        {"state": "running", "credentials_present": True},
    )
    entered, release = asyncio.Event(), asyncio.Event()

    async def incarnation(workspace_id):
        entered.set()
        await release.wait()
        return await source(workspace_id)

    runtime.workspace_incarnation = incarnation
    refresh = asyncio.create_task(service.refresh_credential_presence())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        if change in {"removed", "replaced"}:
            service.registry.evict(ws_id)
        if change == "replaced":
            service.registry.register_new_workspace(
                WorkspaceInfo(ws_id, "new-guest", "running")
            )
        if change == "lifecycle":
            async with service.registry.lifecycle(ws_id):
                pass
        release.set()
        await asyncio.wait_for(refresh, 2)
        assert previous.credentials_present is (True if change == "unchanged" else None)
        if change == "replaced":
            assert service.registry.get_cached(ws_id).credentials_present is None
    finally:
        release.set()
        await asyncio.gather(refresh, return_exceptions=True)
        interface._operations.journal.close()


@pytest.mark.parametrize("evidence", ["none", "adopted"])
async def test_refresh_inspects_only_workspaces_that_can_adopt_a_proof(
    tmp_path, evidence
):
    """Inspecting spawns qemu-img per disk; a heartbeat must not repeat it."""
    ws_id, runtime, service, interface = setup(tmp_path)
    journal = interface._operations.journal
    inspect = runtime.workspace_incarnation
    if evidence == "adopted":
        incarnation, _state = await inspect(str(ws_id))
        journal.checkpoint(
            str(ws_id),
            incarnation,
            {"state": "stopped", "event": "scrubbed", "credentials_present": False},
        )
    runtime.workspace_incarnation = AsyncMock(side_effect=inspect)
    try:
        for _ in range(3):
            await service.refresh_credential_presence()
        known = service.registry.get_cached(ws_id).credentials_present
        assert known is (False if evidence == "adopted" else None)
        assert runtime.workspace_incarnation.await_count == (evidence == "adopted")

        # A boot outside the runner still revokes the stopped scrub evidence.
        service.registry.get_cached(ws_id).status = "running"
        await service.refresh_credential_presence()
        assert not journal.has_checkpoint(str(ws_id))
        assert runtime.workspace_incarnation.await_count == (evidence == "adopted")
    finally:
        journal.close()

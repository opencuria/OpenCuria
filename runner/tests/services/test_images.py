"""Image builds, captures, deletions and clones through the image manager."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from structlog.typing import FilteringBoundLogger

from src.models import (
    QemuResources,
    WorkspaceCredentials,
    WorkspaceInfo,
    WorkspaceSetup,
)
from src.runtime.base import ImageBuild, ImageInstanceInfo, RuntimeBackend
from src.runtime.diagnostics import IMAGE_UNAVAILABLE, OperationRejectedError
from src.services.capture_fence import CaptureFence
from src.services.images import ImageManager
from src.services.workspace_registry import WorkspaceRegistry
from tests.support.runtime import FakeRuntime, runtime_with

WORKSPACE = uuid.UUID(int=81)
CLONE = uuid.UUID(int=82)
IMAGE = ImageInstanceInfo("image-1", str(WORKSPACE), "snap", datetime.now(timezone.utc))
BUILD = ImageBuild("ubuntu:24.04", "true", "/images/a.qcow2", "op-1", None)


class Injector:
    """Credential injection double: records calls, answers *present*."""

    def __init__(self, present: bool = True) -> None:
        self.present = present
        self.calls: list[tuple[str, WorkspaceCredentials]] = []

    async def __call__(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        credentials: WorkspaceCredentials,
        log: FilteringBoundLogger,
    ) -> bool:
        self.calls.append((instance_id, credentials))
        return self.present


def _manager(
    runtime: RuntimeBackend, registry: WorkspaceRegistry | None = None
) -> tuple[ImageManager, WorkspaceRegistry, Injector]:
    registry = registry or WorkspaceRegistry()
    registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "instance-1", "stopped"))
    injector = Injector()
    manager = ImageManager(runtime, registry.get_cached, registry, injector)
    return manager, registry, injector


async def test_builds_need_a_target_and_a_building_runtime() -> None:
    build_image = AsyncMock(return_value={"image_path": BUILD.image_path})
    progress = AsyncMock()
    manager, _, _ = _manager(runtime_with(build_image=build_image))

    assert await manager.build_image(BUILD, progress) == {
        "image_path": "/images/a.qcow2"
    }
    build_image.assert_awaited_once_with(BUILD, progress)
    with pytest.raises(RuntimeError, match="image_path is required"):
        await manager.build_image(ImageBuild("ubuntu:24.04", "true", " ", None, None))
    with pytest.raises(RuntimeError, match="does not support image builds"):
        await _manager(FakeRuntime())[0].build_image(BUILD)


@pytest.mark.parametrize("proof", [None, False, True])
async def test_a_capture_is_clean_only_with_durable_scrub_proof(proof) -> None:
    capture = AsyncMock(return_value=IMAGE)
    manager, _, _ = _manager(runtime_with(create_image_instance=capture))
    if proof is not None:
        manager.scrub_proof_hook = AsyncMock(return_value=proof)

    image = await manager.create_image_instance(
        WORKSPACE, "snap", image_instance_id="image-1", operation_id="op-2"
    )

    assert image is IMAGE
    capture.assert_awaited_once_with(
        "instance-1",
        "snap",
        image_instance_id="image-1",
        operation_id="op-2",
        credential_clean=proof is True,
    )


async def test_a_capture_drains_live_calls_inside_the_lifecycle_and_refuses_new_ones():
    events: list[str] = []
    release = asyncio.Event()
    fence = CaptureFence()

    async def capture(*args: object, **kwargs: object) -> ImageInstanceInfo:
        events.append("capture")
        with pytest.raises(RuntimeError, match="capturing image"):
            fence.check_available(WORKSPACE)
        return IMAGE

    @asynccontextmanager
    async def lifecycle(workspace_id: uuid.UUID) -> AsyncGenerator[None, None]:
        events.append(f"lifecycle {workspace_id}")
        yield

    manager, _, _ = _manager(runtime_with(create_image_instance=capture))
    manager.capture_fence = fence
    manager.lifecycle_context = lifecycle

    async def live_call() -> None:
        async with fence.interaction(WORKSPACE):
            events.append("live call")
            await release.wait()
            events.append("live call done")

    call = asyncio.create_task(live_call())
    await asyncio.sleep(0)
    snapshot = asyncio.create_task(manager.create_image_instance(WORKSPACE, "snap"))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(call, snapshot)

    assert events == [
        "live call",
        f"lifecycle {WORKSPACE}",
        "live call done",
        "capture",
    ]
    fence.check_available(WORKSPACE)


async def test_deleting_an_image_reports_whether_it_existed() -> None:
    delete = AsyncMock(side_effect=[None, FileNotFoundError("gone")])
    manager, _, _ = _manager(runtime_with(delete_image_instance=delete))

    assert await manager.delete_image_reference(image_ref="image-1") == "deleted"
    assert await manager.delete_image_reference(image_ref="image-1") == "already_absent"
    with pytest.raises(RuntimeError, match="image_ref is required"):
        await manager.delete_image_reference(image_ref=" ")
    assert delete.await_count == 2


async def test_a_clone_is_reserved_sized_injected_and_checkpointed() -> None:
    create = AsyncMock(return_value="instance-2")
    manager, registry, injector = _manager(
        runtime_with(create_workspace_from_image_instance=create)
    )
    checkpoints: list[tuple[str, bool | None]] = []

    async def checkpoint(
        workspace_id: uuid.UUID, event: str, *, credentials_present: bool | None
    ) -> None:
        assert workspace_id == CLONE
        checkpoints.append((event, credentials_present))

    manager.checkpoint_hook = checkpoint
    credentials = WorkspaceCredentials(env_vars={"GH_TOKEN": "x"})
    setup = WorkspaceSetup(QemuResources(2, 2048, 20), credentials, "windows")

    result = await manager.create_workspace_from_image_instance("image-1", CLONE, setup)

    assert result == (CLONE, True)
    assert create.await_args is not None
    image_ref, config = create.await_args.args
    assert image_ref == "image-1"
    assert (config.workspace_id, config.image, config.guest_os) == (
        str(CLONE),
        "image-1",
        "windows",
    )
    assert (config.qemu_vcpus, config.qemu_memory_mb, config.qemu_disk_size_gb) == (
        2,
        2048,
        20,
    )
    assert injector.calls == [("instance-2", credentials)]
    assert checkpoints == [("injecting", None), ("workspace:created", True)]
    info = registry.get_cached(CLONE)
    assert (info.instance_id, info.status, info.credentials_present) == (
        "instance-2",
        "running",
        True,
    )


async def test_a_refused_clone_releases_its_reservation() -> None:
    create = AsyncMock(side_effect=OperationRejectedError(IMAGE_UNAVAILABLE, "missing"))
    manager, registry, injector = _manager(
        runtime_with(create_workspace_from_image_instance=create)
    )

    with pytest.raises(OperationRejectedError):
        await manager.create_workspace_from_image_instance(
            "image-1", CLONE, WorkspaceSetup()
        )

    assert registry.find_cached(CLONE) is None
    assert injector.calls == []


async def test_a_clone_that_failed_after_allocation_stays_reserved() -> None:
    create = AsyncMock(side_effect=OSError("disk full"))
    manager, registry, _ = _manager(
        runtime_with(create_workspace_from_image_instance=create)
    )

    with pytest.raises(OSError, match="disk full"):
        await manager.create_workspace_from_image_instance(
            "image-1", CLONE, WorkspaceSetup()
        )

    cached = registry.find_cached(CLONE)
    assert cached is not None
    assert cached.status == "creating"


async def test_a_clone_never_replaces_an_existing_workspace() -> None:
    create = AsyncMock()
    manager, _, _ = _manager(runtime_with(create_workspace_from_image_instance=create))

    with pytest.raises(OperationRejectedError, match="already exists"):
        await manager.create_workspace_from_image_instance(
            "image-1", WORKSPACE, WorkspaceSetup()
        )
    create.assert_not_awaited()


async def test_clones_run_inside_the_new_workspaces_lifecycle() -> None:
    held: list[uuid.UUID] = []

    @asynccontextmanager
    async def lifecycle(workspace_id: uuid.UUID) -> AsyncGenerator[None, None]:
        held.append(workspace_id)
        yield

    create = AsyncMock(return_value="instance-2")
    manager, _, _ = _manager(runtime_with(create_workspace_from_image_instance=create))
    manager.lifecycle_context = lifecycle

    await manager.create_workspace_from_image_instance(
        "image-1", CLONE, WorkspaceSetup()
    )

    assert held == [CLONE]

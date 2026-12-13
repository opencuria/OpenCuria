"""Image instances: scrub-proven captures, generalized copies, deletions and clones."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import libvirt
import pytest

from src.runtime.base import RuntimeInventory, StorageResource, WorkspaceConfig
from src.runtime.diagnostics import (
    GENERALIZE_FAILED,
    IMAGE_INVALID,
    IMAGE_UNAVAILABLE,
    INVALID_RESOURCES,
    WORKSPACE_EXISTS,
    OperationError,
    OperationRejectedError,
)
from src.runtime.qemu.guest_os import LINUX, WINDOWS, guest_for
from src.runtime.qemu.image_instances import _unlink_publication
from src.runtime.qemu.runtime import QemuRuntime
from tests.support.mocks import mocked
from tests.support.qemu import ScratchRuntime, bare_runtime, make_runtime, qcow


@dataclass
class _Capture:
    """A runtime whose capture steps are mocks the tests inspect."""

    runtime: QemuRuntime
    publish: AsyncMock
    prepare_copy: AsyncMock
    generalize: AsyncMock
    cleanup: AsyncMock

    async def capture(self, *, credential_clean: bool = True) -> None:
        await self.runtime.create_image_instance(
            "ws",
            "Captured",
            image_instance_id=_IMAGE,
            operation_id=_OPERATION,
            credential_clean=credential_clean,
        )


def _capture_runtime(tmp_path: Path, guest: str) -> _Capture:
    runtime = bare_runtime(tmp_path)
    runtime._snapshot_dir = tmp_path
    runtime._managed_image_path = lambda reference: tmp_path / f"{reference}.qcow2"
    runtime._guest_cache["ws"] = guest
    published = {
        "created_at": "2026-11-15T00:00:00+00:00",
        "size_bytes": 7,
        "min_disk_size_gb": 64,
        "virtual_size_bytes": 64 * 1024**3,
    }
    capture = _Capture(
        runtime,
        publish=AsyncMock(return_value=published),
        prepare_copy=AsyncMock(return_value=tmp_path / "copy.qcow2"),
        generalize=AsyncMock(),
        cleanup=AsyncMock(),
    )
    runtime._publish_capture = capture.publish
    runtime._prepare_capture_copy = capture.prepare_copy
    runtime._await_generalized = capture.generalize
    runtime._cleanup_build_instance = capture.cleanup
    return capture


_IMAGE = "11111111-1111-4111-8111-111111111111"
_OPERATION = "22222222-2222-4222-8222-222222222222"


async def test_windows_capture_generalizes_a_copy_and_keeps_the_source(
    tmp_path,
) -> None:
    capture = _capture_runtime(tmp_path, WINDOWS)
    await capture.capture()
    copy_id = f"image-capture-{_OPERATION}"
    capture.prepare_copy.assert_awaited_once()
    assert capture.prepare_copy.call_args.args[:2] == ("ws", copy_id)
    capture.generalize.assert_awaited_once_with(copy_id)
    source, disk, _, manifest = capture.publish.call_args.args
    assert (source, disk) == ("ws", tmp_path / "copy.qcow2")
    assert manifest["guest_os"] == WINDOWS
    assert manifest["kind"] == "capture"
    capture.cleanup.assert_awaited_once_with(copy_id)


async def test_failed_generalize_removes_the_copy_and_publishes_nothing(
    tmp_path,
) -> None:
    capture = _capture_runtime(tmp_path, WINDOWS)
    capture.generalize.side_effect = OperationError(GENERALIZE_FAILED, "x")
    with pytest.raises(OperationError):
        await capture.capture()
    capture.publish.assert_not_awaited()
    capture.cleanup.assert_awaited_once_with(f"image-capture-{_OPERATION}")


async def test_linux_capture_publishes_the_source_disk_unchanged(tmp_path) -> None:
    capture = _capture_runtime(tmp_path, LINUX)
    await capture.capture()
    capture.prepare_copy.assert_not_awaited()
    source, disk, _, manifest = capture.publish.call_args.args
    assert (source, disk) == ("ws", capture.runtime._disk_path("ws"))
    assert "guest_os" not in manifest


async def test_capture_still_requires_scrub_proof(tmp_path) -> None:
    capture = _capture_runtime(tmp_path, WINDOWS)
    with pytest.raises(RuntimeError, match="scrub proof"):
        await capture.capture(credential_clean=False)
    capture.prepare_copy.assert_not_awaited()


async def test_capture_self_contained_stopped_scrubbed_and_exclusive(tmp_path):
    r = make_runtime(tmp_path)
    source = r._snapshot_dir / "source.qcow2"
    qcow(source)
    disk = r._disk_dir / "workspace.qcow2"
    qcow(disk, source)
    domain = MagicMock()
    r._get_domain = lambda instance_id: domain
    domain.state.return_value = (libvirt.VIR_DOMAIN_RUNNING, 0)
    image_id = str(uuid.uuid4())
    with pytest.raises(RuntimeError, match="shut off"):
        await r.create_image_instance(
            "workspace",
            "quoted\n=name",
            image_instance_id=image_id,
            operation_id="op",
            credential_clean=True,
        )
    domain.state.return_value = (libvirt.VIR_DOMAIN_SHUTOFF, 0)
    with pytest.raises(RuntimeError, match="scrub"):
        await r.create_image_instance(
            "workspace", "name", image_instance_id=image_id, operation_id="op"
        )
    image = await r.create_image_instance(
        "workspace",
        "quoted\n=name",
        image_instance_id=image_id,
        operation_id="op",
        credential_clean=True,
    )
    target = r._snapshot_dir / (image_id + ".qcow2")
    assert not (await r._image_info(target)).get("backing-filename")
    assert image.name == "quoted\n=name"
    with pytest.raises(FileExistsError):
        await r.create_image_instance(
            "workspace",
            "name",
            image_instance_id=image_id,
            operation_id="op",
            credential_clean=True,
        )
    scan = await r.inventory()
    assert scan.complete
    published = next(item for item in scan.resources if item.resource_id == str(target))
    assert published.state == "ready"
    assert published.metadata["name"] == image.name
    await r.delete_image_instance(image_id)
    assert not target.exists()
    assert not target.with_suffix(".manifest.json").exists()
    await r.delete_image_instance(image_id)


async def test_capture_descendant_and_unreadable_scan_block_delete(tmp_path):
    r = make_runtime(tmp_path)
    source = r._snapshot_dir / "parent.qcow2"
    qcow(source)
    child = r._snapshot_dir / "child.qcow2"
    qcow(child, source)
    with pytest.raises(RuntimeError, match="dependents"):
        await r.delete_image_instance("parent")
    child.unlink()
    bad = r._disk_dir / "broken.qcow2"
    bad.write_bytes(b"broken")  # qemu info may treat raw, force an actual failure

    def offline() -> libvirt.virConnect:
        raise libvirt.libvirtError("offline")

    r._libvirt_conn = offline
    with pytest.raises(RuntimeError, match="Incomplete"):
        await r.delete_image_instance("parent")
    assert source.exists()


async def test_capture_reports_the_actual_virtual_disk_floor(tmp_path):
    r = make_runtime(tmp_path)
    qcow(r._disk_path("source"))
    domain = MagicMock()
    domain.state.return_value = (libvirt.VIR_DOMAIN_SHUTOFF, 0)
    r._get_domain = MagicMock(return_value=domain)
    image = await r.create_image_instance(
        "source",
        "measured",
        image_instance_id=str(uuid.uuid4()),
        operation_id="capture",
        credential_clean=True,
    )
    assert image.virtual_size_bytes == 8 * 1024**2
    assert image.min_disk_size_gb == 1
    target = str(r._managed_image_path(image.image_ref))
    scan = await r.inventory()
    resource = next(item for item in scan.resources if item.resource_id == target)
    assert (resource.state, resource.virtual_bytes) == ("ready", 8 * 1024**2)
    assert resource.metadata["min_disk_size_gb"] == 1


def _published(r: ScratchRuntime, reference: str, guest_os: str | None) -> Path:
    """Publication files of *reference*; the marker records *guest_os*."""
    target = r._snapshot_dir / f"{reference}.qcow2"
    target.write_bytes(b"qcow2")
    marker = {"guest_os": guest_os} if guest_os else {}
    target.with_suffix(".manifest.json").write_text(json.dumps(marker))
    return target


def _cloning(r: ScratchRuntime) -> tuple[AsyncMock, AsyncMock, list[str]]:
    """Stand in for disk publication and the guest start; record readiness waits."""
    steps: list[str] = []
    overlay = AsyncMock(return_value=r._disk_dir / "clone.qcow2")
    define = AsyncMock(side_effect=lambda *args: steps.append("define"))
    r._create_overlay_disk = overlay
    r._define_and_start_guest = define
    r._wait_for_ssh = AsyncMock(side_effect=lambda *args: steps.append("ssh"))
    r._wait_for_cloud_init = AsyncMock(side_effect=lambda *a: steps.append("init"))
    return overlay, define, steps


async def test_a_clone_needs_a_published_image_and_valid_resources(tmp_path) -> None:
    r = make_runtime(tmp_path)
    overlay, define, _ = _cloning(r)
    config = WorkspaceConfig(workspace_id="clone", image="published")
    with pytest.raises(OperationRejectedError) as missing:
        await r.create_workspace_from_image_instance("published", config)
    assert missing.value.code == IMAGE_UNAVAILABLE
    target = _published(r, "published", None)
    target.with_suffix(".manifest.json").unlink()
    with pytest.raises(OperationRejectedError) as unpublished:
        await r.create_workspace_from_image_instance("published", config)
    assert unpublished.value.code == IMAGE_INVALID
    _published(r, "published", None)
    zero = WorkspaceConfig(workspace_id="clone", image="published", qemu_vcpus=0)
    with pytest.raises(OperationRejectedError) as invalid:
        await r.create_workspace_from_image_instance("published", zero)
    assert invalid.value.code == INVALID_RESOURCES
    with pytest.raises(ValueError, match="Invalid image ID"):
        await r.create_workspace_from_image_instance("../published", config)
    existing = MagicMock()
    existing.name.return_value = r._domain_name("clone")
    r.conn.listAllDomains.return_value = [existing]
    with pytest.raises(OperationRejectedError) as taken:
        await r.create_workspace_from_image_instance("published", config)
    assert taken.value.code == WORKSPACE_EXISTS
    overlay.assert_not_awaited()
    define.assert_not_awaited()


async def test_a_clone_boots_the_image_guest_with_default_resources(tmp_path) -> None:
    r = make_runtime(tmp_path)
    overlay, define, steps = _cloning(r)
    target = _published(r, "published", WINDOWS)
    assert (
        await r.create_workspace_from_image_instance(
            "published", WorkspaceConfig(workspace_id="clone", image="published")
        )
        == "clone"
    )
    overlay.assert_awaited_once_with("clone", disk_size_gb=1, base_image=str(target))
    [(instance_id, launch)] = [call.args for call in define.await_args_list]
    assert instance_id == "clone"
    assert (launch.guest.name, launch.vcpus, launch.memory_mb) == (WINDOWS, 1, 128)
    assert (launch.network, launch.seed_action) == (True, "boot")
    assert steps == ["define", "ssh", "init"]


async def test_a_clone_takes_the_requested_resources(tmp_path) -> None:
    r = make_runtime(tmp_path)
    overlay, define, _ = _cloning(r)
    _published(r, "published", None)
    config = WorkspaceConfig(
        workspace_id="clone",
        image="published",
        qemu_vcpus=4,
        qemu_memory_mb=8192,
        qemu_disk_size_gb=64,
    )
    await r.create_workspace_from_image_instance("published", config)
    assert overlay.call_args.kwargs["disk_size_gb"] == 64
    launch = define.call_args.args[1]
    assert (launch.guest.name, launch.vcpus, launch.memory_mb) == (LINUX, 4, 8192)


async def test_a_capture_needs_its_deterministic_identity(tmp_path) -> None:
    capture = _capture_runtime(tmp_path, WINDOWS)
    for identity in (
        {"image_instance_id": None, "operation_id": _OPERATION},
        {"image_instance_id": _IMAGE, "operation_id": None},
    ):
        with pytest.raises(RuntimeError, match="deterministic identity"):
            await capture.runtime.create_image_instance(
                "ws", "Captured", credential_clean=True, **identity
            )
    with pytest.raises(ValueError, match="badly formed"):
        await capture.runtime.create_image_instance(
            "ws",
            "Captured",
            image_instance_id="not-a-uuid",
            operation_id=_OPERATION,
            credential_clean=True,
        )
    with pytest.raises(ValueError, match="valid operation UUID"):
        await capture.runtime.create_image_instance(
            "ws",
            "Captured",
            image_instance_id=_IMAGE,
            operation_id="capture-1",
            credential_clean=True,
        )
    capture.prepare_copy.assert_not_awaited()
    capture.publish.assert_not_awaited()
    capture.cleanup.assert_not_awaited()


@pytest.mark.parametrize(
    ("virtual_size", "size_gb"), [(8 * 1024**2, 1), (64 * 1024**3 + 1, 65)]
)
async def test_a_capture_copy_boots_offline_to_generalize(
    tmp_path, virtual_size, size_gb
) -> None:
    runtime = bare_runtime(tmp_path)
    domain = MagicMock()
    domain.state.return_value = (libvirt.VIR_DOMAIN_SHUTOFF, 0)
    runtime._get_domain = MagicMock(return_value=domain)
    runtime._image_info = AsyncMock(return_value={"virtual-size": virtual_size})
    runtime._create_overlay_disk = AsyncMock(return_value=tmp_path / "copy.qcow2")
    runtime._define_and_start_guest = AsyncMock()
    guest = guest_for(WINDOWS)
    copy = await runtime._prepare_capture_copy("ws", "image-capture-1", guest)
    assert copy == tmp_path / "copy.qcow2"
    mocked(runtime._create_overlay_disk).assert_awaited_once_with(
        "image-capture-1",
        disk_size_gb=size_gb,
        base_image=str(runtime._disk_path("ws")),
    )
    launch = mocked(runtime._define_and_start_guest).call_args.args[1]
    assert (launch.network, launch.seed_action) == (False, "generalize")
    # The build settings (1 vCPU, 2048 MiB) never undercut the guest minimum.
    assert (launch.vcpus, launch.memory_mb) == (2, 4096)
    domain.state.return_value = (libvirt.VIR_DOMAIN_RUNNING, 0)
    with pytest.raises(RuntimeError, match="shut off"):
        await runtime._prepare_capture_copy("ws", "image-capture-2", guest)
    mocked(runtime._create_overlay_disk).assert_awaited_once()


async def test_an_interrupted_capture_removes_exactly_its_copy(tmp_path) -> None:
    runtime = bare_runtime(tmp_path)
    runtime.remove_workspace = AsyncMock()
    runtime.workspace_removed = AsyncMock(return_value=True)
    await runtime.recover_interrupted_capture(_OPERATION)
    copy_id = f"image-capture-{_OPERATION}"
    mocked(runtime.remove_workspace).assert_awaited_once_with(copy_id)
    mocked(runtime.workspace_removed).assert_awaited_once_with(copy_id)
    # Any spelling of the operation names the same, single copy.
    await runtime.recover_interrupted_capture("{" + _OPERATION.replace("-", "") + "}")
    mocked(runtime.remove_workspace).assert_awaited_with(copy_id)
    runtime.workspace_removed = AsyncMock(return_value=False)
    with pytest.raises(RuntimeError, match="remain present"):
        await runtime.recover_interrupted_capture(_OPERATION)
    with pytest.raises(ValueError, match="valid operation UUID"):
        await runtime.recover_interrupted_capture("../other")
    assert mocked(runtime.remove_workspace).await_count == 3


async def test_only_a_ready_image_without_dependents_is_deleted(tmp_path) -> None:
    r = make_runtime(tmp_path)
    target = _published(r, "image-1", None)
    key = str(target)
    child = StorageResource("disk-1", "disk", True, dependencies=[key])
    for resources, message in (
        ([child], "physical dependents: disk-1"),
        ([StorageResource(key, "image", True, state="unverified")], "Unknown image"),
    ):
        r.inventory = AsyncMock(
            return_value=RuntimeInventory(complete=True, resources=resources)
        )
        with pytest.raises(RuntimeError, match=message):
            await r.delete_image_instance("image-1")
        assert target.exists()
    ready = StorageResource(key, "image", True, state="ready")
    r.inventory = AsyncMock(return_value=RuntimeInventory(True, resources=[ready]))
    await r.delete_image_instance("image-1")
    assert not target.exists()
    assert not target.with_suffix(".manifest.json").exists()


def test_unlinking_a_publication_removes_image_and_marker(tmp_path) -> None:
    target = tmp_path / "image.qcow2"
    marker = target.with_suffix(".manifest.json")
    marker.write_text("{}")
    _unlink_publication(target)
    assert not marker.exists()
    # Nothing left and no folder: an already deleted image is no error.
    _unlink_publication(tmp_path / "gone" / "image.qcow2")
    marker.mkdir()
    with pytest.raises(OSError, match="directory"):
        _unlink_publication(target)

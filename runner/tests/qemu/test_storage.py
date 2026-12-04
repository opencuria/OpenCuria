"""Real qcow2 publication and backing graph tests; mocked hypervisor only."""

import asyncio
import hashlib
import io
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.operations.commands import CommandResult
from src.runtime.base import WorkspaceConfig
from src.runtime.qemu.host import libvirt
from src.runtime.qemu.host_commands import run_tool
from src.runtime.qemu.storage import sha256_digest, storage_mutation
from tests.support.interface import make_executor
from tests.support.qemu import (
    cloud_init_domain,
    incarnation,
    make_runtime,
    qcow,
    source_domain,
)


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


async def test_publication_marker_enospc_rolls_back_and_rejects_invalid_path(
    tmp_path, monkeypatch
):
    r = make_runtime(tmp_path)
    disk = r._disk_dir / "workspace.qcow2"
    qcow(disk)
    target = r._snapshot_dir / "target.qcow2"
    import os

    original = os.fsync
    calls = 0

    def fail(fd):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise OSError("ENOSPC")
        original(fd)

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="ENOSPC"):
        await r._publish_image(disk, target, {"operation_id": "op"})
    assert not target.exists()
    assert not target.with_suffix(".manifest.json").exists()
    assert not list(r._snapshot_dir.glob("*.tmp-*"))
    scan = await r.inventory()
    assert scan.complete, scan.errors
    assert disk.exists()
    for reference in ("../escape", "/srv/foreign.qcow2", "x/y"):
        with pytest.raises(
            ValueError, match=r"Image outside managed storage|Invalid image ID"
        ):
            r._managed_image_path(reference)
    link = r._snapshot_dir / "link.qcow2"
    link.symlink_to(disk)
    with pytest.raises(ValueError, match="Symlink image path refused"):
        r._managed_image_path(str(link))


async def test_mutation_cancellation_drains_thread_and_holds_lock():
    import threading

    entered, release = threading.Event(), threading.Event()

    class Runtime:
        @storage_mutation
        async def change(self):
            def effect():
                entered.set()
                release.wait()

            await asyncio.to_thread(effect)

    r = Runtime()
    first = asyncio.create_task(r.change())
    await asyncio.to_thread(entered.wait)
    first.cancel()
    second = asyncio.create_task(r.change())
    try:
        await asyncio.sleep(0.02)
        first.cancel()
        await asyncio.sleep(0.02)
        assert not first.done()
        assert not second.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    await second


async def test_journal_recovers_exact_publication_without_rerun(tmp_path):
    from src.config import RunnerSettings
    from src.operations.executor import COMMANDS
    from src.service import WorkspaceService
    from src.services.operation_journal import Journal

    r = make_runtime(tmp_path)
    source = r._disk_dir / "workspace.qcow2"
    qcow(source)
    image_id = str(uuid.uuid4())
    target = r._snapshot_dir / (image_id + ".qcow2")
    identity = {
        "task_id": "op",
        "operation_id": "op",
        "attempt": 1,
        "target": image_id,
        "runner_id": "runner",
        "image_instance_id": image_id,
        "build_job_id": "job",
        "image_path": str(target),
    }
    journal = Journal(str(tmp_path / "journal"), defer_recovery=True)
    journal.begin("task:build_image", identity)
    await r._publish_image(
        source,
        target,
        {"operation_id": "op", "image_instance_id": image_id, "kind": "build"},
    )
    journal.close()
    service = WorkspaceService(r, RunnerSettings())

    class Socket:
        def __init__(self):
            from unittest.mock import AsyncMock

            self.handlers: dict[str, dict[str, Any]] = {
                "/": {event: AsyncMock() for event in COMMANDS}
            }
            self.emit = AsyncMock()

        def on(self, event, handler):
            self.handlers["/"][event] = handler

    socket = Socket()
    reopened = Journal(str(tmp_path / "journal"), defer_recovery=True)
    executor = make_executor(socket, reopened, service.publication_evidence)
    await executor.replay()
    event, result = reopened.pending()[0]
    assert event == "image:built"
    assert result["image_path"] == str(target)
    await socket.handlers["/"]["task:build_image"](identity)
    assert reopened.pending()[0][0] == "image:built"
    reopened.close()


async def test_source_scrub_survives_corrupt_output_but_not_external_disk_write(
    tmp_path,
):
    from src.config import RunnerSettings
    from src.service import WorkspaceService
    from src.services.operation_journal import Journal

    r = make_runtime(tmp_path)
    ws = str(uuid.uuid4())
    disk = r._disk_path(ws)
    qcow(disk)
    source_domain(r, ws, disk)
    service = WorkspaceService(r, RunnerSettings())
    observed = await service.workspace_incarnation(ws)
    assert observed
    assert observed[1] == "exited"
    journal = Journal(str(tmp_path / "journal"))
    journal.checkpoint(
        ws,
        observed[0],
        {"state": "exited", "event": "scrubbed", "credentials_present": False},
    )
    # Failed ENOSPC conversion can leave an unreadable qcow header.
    output = r._snapshot_dir / "capture.tmp"
    qcow(output)
    with output.open("r+b") as stream:
        stream.truncate(80)
    assert not (await r.inventory()).complete
    assert journal.proof(ws, await incarnation(service, ws))
    with pytest.raises(RuntimeError, match="Incomplete"):
        await r.remove_workspace(ws)
    journal.close()
    await run_tool(
        ["qemu-io", "-f", "qcow2", "-c", "write 0 4096", str(disk)],
        failure="qemu-io could not write the disk",
    )
    journal = Journal(str(tmp_path / "journal"))
    assert journal.proof(ws, await incarnation(service, ws)) is None
    journal.close()


async def test_truncated_conversion_failure_retains_safe_source_evidence(tmp_path):
    from src.config import RunnerSettings
    from src.operations.executor import COMMANDS
    from src.service import WorkspaceService
    from src.services.operation_journal import Journal

    r = make_runtime(tmp_path)
    ws = str(uuid.uuid4())
    disk = r._disk_path(ws)
    qcow(disk)
    source_domain(r, ws, disk)
    service = WorkspaceService(r, RunnerSettings())
    journal = Journal(str(tmp_path / "journal"))
    journal.checkpoint(
        ws,
        await incarnation(service, ws),
        {"state": "exited", "event": "scrubbed", "credentials_present": False},
    )
    journal.close()

    class Socket:
        def __init__(self):
            self.handlers: dict[str, dict[str, Any]] = {
                "/": dict.fromkeys(COMMANDS, handler)
            }
            self.emit = AsyncMock()

        def on(self, event, handler):
            self.handlers["/"][event] = handler

    async def handler(data):
        output = r._snapshot_dir / "failed-conversion.tmp"
        qcow(output)
        with output.open("r+b") as stream:
            stream.truncate(80)
        return CommandResult(
            "image_instance:failed", {"error": "No space left on device"}
        )

    socket = Socket()
    executor = make_executor(
        socket, Journal(str(tmp_path / "journal")), observer=service
    )
    await socket.handlers["/"]["task:create_image_instance"](
        {
            "task_id": "capture",
            "operation_id": "capture",
            "runner_id": "runner",
            "attempt": 1,
            "target": ws,
            "workspace_id": ws,
        }
    )
    _, result = executor.journal.pending()[0]
    assert result["execution_finished"]
    assert result["outcome_known"]
    assert not (await r.inventory()).complete
    executor.journal.close()


@pytest.mark.parametrize("cached_clean", [False, True])
async def test_image_manager_never_bypasses_latest_scrub_proof(cached_clean):
    from src.services.images import ImageManager

    ws = uuid.uuid4()
    info = MagicMock(credentials_present=not cached_clean, instance_id=str(ws))
    runtime = MagicMock(
        create_image_instance=AsyncMock(side_effect=RuntimeError("scrub required")),
    )
    manager = ImageManager(
        get_cached=lambda workspace_id: info, get_runtime=lambda workspace_id: runtime
    )
    # Caller/cache booleans cannot replace durable source evidence.
    with pytest.raises(RuntimeError, match="scrub"):
        await manager.create_image_instance(ws, "capture", credential_clean=True)
    assert runtime.create_image_instance.call_args.kwargs["credential_clean"] is False
    scrub_proof = AsyncMock(return_value=False)
    manager.scrub_proof_hook = scrub_proof
    with pytest.raises(RuntimeError, match="scrub"):
        await manager.create_image_instance(ws, "capture")
    scrub_proof.assert_awaited_once_with(ws)
    assert runtime.create_image_instance.call_args.kwargs["credential_clean"] is False


def test_publication_hash_cache_invalidates_same_size_and_mtime(tmp_path, monkeypatch):
    import os

    from src.runtime.qemu import host

    r = make_runtime(tmp_path)
    disk = r._snapshot_dir / "publication.qcow2"
    disk.write_bytes(b"original")
    original_stat = disk.stat()
    digest = host.sha256_digest
    calls = []

    def counted(stream):
        calls.append(True)
        return digest(stream)

    monkeypatch.setattr(host, "sha256_digest", counted)
    expected = r._publication_digest(disk)
    assert r._publication_digest(disk) == expected
    assert len(calls) == 1
    # Filesystem timestamps may have coarse clock granularity.
    import time

    time.sleep(0.02)
    disk.write_bytes(b"foreign!")
    os.utime(disk, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    assert r._publication_digest(disk) != expected
    assert len(calls) == 2
    assert disk.read_bytes() == b"foreign!"
    disk.unlink()
    disk.symlink_to(r._disk_dir)
    with pytest.raises(ValueError, match="regular"):
        r._publication_digest(disk)


async def test_cached_publication_foreign_overwrite_cannot_be_deleted(tmp_path):
    import json

    r = make_runtime(tmp_path)
    target = r._snapshot_dir / "verified.qcow2"
    qcow(target)
    digest = r._publication_digest(target)
    target.with_suffix(".manifest.json").write_text(
        json.dumps(
            {
                "image_path": str(target.absolute()),
                "size_bytes": target.stat().st_size,
                "sha256": digest,
            }
        )
    )
    assert (await r.inventory()).complete
    before = target.stat()
    await asyncio.sleep(0.02)
    # Same file length and mtime, different content; ctime must invalidate SHA.
    with target.open("r+b") as stream:
        stream.seek(-1, 2)
        stream.write(b"!")
    import os

    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(RuntimeError, match="Unknown image"):
        await r.delete_image_instance("verified")
    assert target.exists()
    assert target.with_suffix(".manifest.json").exists()


async def test_unpublished_images_keep_physical_dependencies_but_cannot_be_used(
    tmp_path,
):
    r = make_runtime(tmp_path)
    base = tmp_path / "images" / "base.qcow2"
    qcow(base)
    child = r._snapshot_dir / "unpublished.qcow2"
    qcow(child, base)
    child.with_suffix(".meta").write_text("snapshot_id=unpublished\n")
    scan = await r.inventory()
    assert scan.complete
    resources = {item.resource_id: item for item in scan.resources}
    for path in (base, child):
        assert resources[str(path)].kind == "disk"
        assert resources[str(path)].state == "unknown"
        assert resources[str(path)].aliases == [str(path)]
    assert resources[str(child)].dependencies == [str(base)]
    with pytest.raises(RuntimeError, match="Unknown image"):
        await r.delete_image_instance("unpublished")
    with pytest.raises(RuntimeError, match="published image manifest"):
        await r.create_workspace_from_image_instance(
            "unpublished", WorkspaceConfig(workspace_id="clone", image="unpublished")
        )
    assert not r._disk_path("clone").exists()
    assert child.exists()


async def test_cloud_init_inventory_exact_ownership_and_orphans(tmp_path):
    r = make_runtime(tmp_path)
    ws = str(uuid.uuid4())
    disk = r._disk_path(ws)
    qcow(disk)
    domain, iso = cloud_init_domain(r, ws, disk)
    arbitrary = r._disk_dir / "unrecognized.iso"
    arbitrary.write_bytes(bytes(2048))
    domain.XMLDesc.return_value = domain.XMLDesc.return_value.replace(
        "</devices>", f"<disk><source file='{arbitrary}'/></disk></devices>"
    )
    orphan = r._cloud_init_iso_path(str(uuid.uuid4()))
    orphan.write_bytes(bytes(2048))
    scan = await r.inventory()
    assert scan.complete
    by_id = {resource.resource_id: resource for resource in scan.resources}
    assert by_id[str(iso)].metadata == {
        "workspace_id": ws,
        "role": "cloud_init",
        "filesystem_id": str(iso.stat().st_dev),
        "file_identity": f"{iso.stat().st_dev}:{iso.stat().st_ino}",
    }
    assert by_id[str(disk)].metadata["workspace_id"] == ws
    assert by_id[str(disk)].metadata["file_identity"] == (
        f"{disk.stat().st_dev}:{disk.stat().st_ino}"
    )
    assert by_id[str(iso)].state == "observed"
    for path in (arbitrary, orphan):
        assert by_id[str(path)].state == "unknown"
        assert "workspace_id" not in by_id[str(path)].metadata
        assert by_id[str(path)].metadata["filesystem_id"] == str(path.stat().st_dev)


@pytest.mark.parametrize("late", [False, True])
async def test_cloud_init_shared_consumer_blocks_workspace_unlink(tmp_path, late):
    r = make_runtime(tmp_path)
    ws = str(uuid.uuid4())
    disk = r._disk_path(ws)
    qcow(disk)
    domain, iso = cloud_init_domain(r, ws, disk)
    r._ssh_states = {}
    r._destroy_workspace_network = AsyncMock()
    foreign = MagicMock()
    foreign.name.return_value = "foreign-seed-consumer"
    foreign.XMLDesc.return_value = (
        f"<domain><devices><disk><source file='{iso}'/></disk></devices></domain>"
    )
    domains = r.conn.listAllDomains.return_value
    if late:

        def undefine(_flags: int) -> None:
            domains.remove(domain)
            domains.append(foreign)

        domain.undefineFlags.side_effect = undefine
    else:
        domains.append(foreign)
    with pytest.raises(RuntimeError, match="dependents"):
        await r.remove_workspace(ws)
    assert disk.exists()
    assert iso.exists()
    if not late:
        domain.undefineFlags.assert_not_called()
        domain.destroy.assert_not_called()


async def test_standalone_capture_survives_origin_disk_and_seed_removal(tmp_path):
    r = make_runtime(tmp_path)
    ws = str(uuid.uuid4())
    disk = r._disk_path(ws)
    qcow(disk)
    domain, iso = cloud_init_domain(r, ws, disk)
    image_id = str(uuid.uuid4())
    await r.create_image_instance(
        ws,
        "independent",
        image_instance_id=image_id,
        operation_id="capture",
        credential_clean=True,
    )
    r._ssh_states = {}
    r._host_key_cache = {}
    r._host_key_file = lambda instance_id: tmp_path / "host-key"
    r._destroy_workspace_network = AsyncMock()
    domain.undefineFlags.side_effect = lambda _: setattr(
        r.conn.listAllDomains, "return_value", []
    )
    await r.remove_workspace(ws)
    assert not disk.exists()
    assert not iso.exists()
    target = r._snapshot_dir / (image_id + ".qcow2")
    assert target.exists()
    assert not (await r._image_info(target)).get("backing-filename")
    await run_tool(["qemu-img", "check", str(target)], failure="qemu-img check failed")
    scan = await r.inventory()
    assert scan.complete
    published = next(x for x in scan.resources if x.resource_id == str(target))
    assert published.state == "ready"
    assert not published.dependencies
    assert published.metadata["image_instance_id"] == image_id
    assert published.metadata["filesystem_id"] == str(target.stat().st_dev)
    assert published.metadata["file_identity"] == (
        f"{target.stat().st_dev}:{target.stat().st_ino}"
    )


async def test_qemu_empty_roots_and_hardlinks_deduplicate_filesystems(
    tmp_path, monkeypatch
):
    import os

    r = make_runtime(tmp_path)
    statvfs = os.statvfs
    calls = []

    def counted(path):
        calls.append(path)
        return statvfs(path)

    monkeypatch.setattr(os, "statvfs", counted)
    empty = await r.inventory()
    assert empty.complete
    assert len(empty.filesystems) == 1
    assert empty.filesystems[0]["filesystem_id"] == str(r._disk_dir.stat().st_dev)
    assert calls == [r._disk_dir]
    calls.clear()
    disk = r._disk_dir / "workspace.qcow2"
    qcow(disk)
    alias = r._snapshot_dir / "hardlink.qcow2"
    os.link(disk, alias)
    scan = await r.inventory()
    assert scan.complete
    assert len(scan.filesystems) == 1
    assert calls == [r._disk_dir]
    resources = {item.resource_id: item for item in scan.resources}
    assert set(resources) == {str(disk), str(alias)}
    assert resources[str(disk)].metadata == resources[str(alias)].metadata
    assert resources[str(disk)].allocated_bytes == disk.stat().st_blocks * 512
    assert resources[str(disk)].metadata["file_identity"] == (
        f"{disk.stat().st_dev}:{disk.stat().st_ino}"
    )


@pytest.mark.parametrize("nested", [False, True])
async def test_qemu_external_backing_filesystem_and_unavailable_capacity(
    tmp_path, monkeypatch, nested
):
    import os

    r = make_runtime(tmp_path)
    directory = r._snapshot_dir / "nested" if nested else tmp_path
    directory.mkdir(exist_ok=True)
    external = directory / "external.qcow2"
    qcow(external)
    disk = r._disk_dir / "workspace.qcow2"
    qcow(disk, external)
    real_stat = Path.stat
    real_statvfs = os.statvfs
    calls = []

    def stat(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if path == external:
            return SimpleNamespace(
                st_dev=987654,
                st_mode=result.st_mode,
                st_ino=result.st_ino,
                st_blocks=result.st_blocks,
                st_size=result.st_size,
            )
        return result

    def statvfs(path):
        calls.append(path)
        return real_statvfs(path)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(os, "statvfs", statvfs)
    scan = await r.inventory()
    assert scan.complete
    assert calls == [r._disk_dir, external]
    assert {fs["filesystem_id"] for fs in scan.filesystems} == {
        str(r._disk_dir.stat().st_dev),
        "987654",
    }
    resources = {item.resource_id: item for item in scan.resources}
    assert resources[str(disk)].dependencies == [str(external)]
    assert resources[str(external)].managed is nested
    assert resources[str(external)].metadata["filesystem_id"] == "987654"

    def unavailable(path):
        if path == external:
            raise OSError("unavailable")
        return real_statvfs(path)

    monkeypatch.setattr(os, "statvfs", unavailable)
    scan = await r.inventory()
    assert not scan.complete
    assert len(scan.filesystems) == 1
    assert any("Filesystem inspection failed" in error for error in scan.errors)


@pytest.mark.parametrize("content", [b"", b"publication", b"x" * (3 * 1024 * 1024 + 7)])
def test_stream_digest_matches_sha256_without_unbounded_reads(content):
    class BoundedStream(io.BytesIO):
        def read(self, size: int | None = -1, /) -> bytes:
            assert size is not None
            assert 0 < size <= 1024 * 1024
            return super().read(size)

    assert sha256_digest(BoundedStream(content)) == hashlib.sha256(content).hexdigest()


def test_unreadable_stream_does_not_publish_partial_hash():
    class BrokenStream(io.BytesIO):
        def read(self, size: int | None = -1, /) -> bytes:
            raise OSError("unreadable publication")

    with pytest.raises(OSError, match="unreadable publication"):
        sha256_digest(BrokenStream(b"image"))


async def test_child_task_does_not_inherit_storage_mutation_permission():
    entered, release, child_entered = asyncio.Event(), asyncio.Event(), asyncio.Event()
    children = []

    class Runtime:
        @storage_mutation
        async def parent(self):
            children.append(asyncio.create_task(self.child()))
            entered.set()
            await release.wait()

        @storage_mutation
        async def child(self):
            child_entered.set()

    r = Runtime()
    task = asyncio.create_task(r.parent())
    await entered.wait()
    try:
        await asyncio.sleep(0.02)
        assert not child_entered.is_set()
    finally:
        release.set()
    await task
    await asyncio.gather(*children)
    assert child_entered.is_set()

"""Failed image publication releases inventory without touching other images."""

import asyncio
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import libvirt
import pytest

from src.runtime.base import WorkspaceConfig
from tests.support.qemu import make_runtime, qcow

RUNNER_ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("failure", ["convert", "inspect"])
async def test_failed_publication_cleans_owned_outputs_and_unblocks_inventory(
    tmp_path, monkeypatch, failure
):
    r = make_runtime(tmp_path)
    source = r._disk_path("source")
    qcow(source)
    other = r._snapshot_dir / "other.qcow2"
    await r._publish_image(source, other, {"operation_id": "other"})
    target = r._snapshot_dir / "failed.qcow2"
    original = asyncio.create_subprocess_exec

    async def subprocess(*args, **kwargs):
        if args[:2] == ("qemu-img", failure):
            if failure == "convert":
                await asyncio.to_thread(
                    Path(args[-1]).write_bytes, b"truncated conversion"
                )
            return SimpleNamespace(
                communicate=AsyncMock(return_value=(b"", b"injected failure")),
                returncode=1,
            )
        return await original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "create_subprocess_exec", subprocess)
        if failure == "inspect":
            patch.setattr(r, "_image_info", AsyncMock(side_effect=OSError("inspect")))
        with pytest.raises((RuntimeError, OSError)):
            await r._publish_image(source, target, {"operation_id": "failed"})
    assert not target.exists()
    assert not target.with_suffix(".manifest.json").exists()
    assert not list(r._snapshot_dir.glob("*.tmp-*"))
    assert not list(r._snapshot_dir.glob(".publication-*"))
    scan = await r.inventory()
    assert scan.complete, scan.errors
    await r.delete_image_instance("other")
    assert not other.exists()
    assert source.exists()
    # The same immutable target can be used again after a known failed attempt.
    await r._publish_image(source, target, {"operation_id": "retry"})
    assert (await r.inventory()).complete


@pytest.mark.parametrize("failed_fsync", [1, 4])
async def test_commit_failure_rolls_back_unpublished_outputs_but_keeps_commit(
    tmp_path, monkeypatch, failed_fsync
):
    r = make_runtime(tmp_path)
    source = r._disk_path("source")
    qcow(source)
    target = r._snapshot_dir / "target.qcow2"
    original = os.fsync
    calls = 0
    failed_once = False

    def fsync(fd):
        nonlocal calls, failed_once
        if any(
            path.stat().st_size
            for path in r._snapshot_dir.glob(".publication-*/disk.part")
        ):
            calls += 1
        if calls == failed_fsync and not failed_once:
            failed_once = True
            raise OSError("injected fsync failure")
        return original(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fsync)
        with pytest.raises(OSError, match="injected fsync"):
            await r._publish_image(source, target, {"operation_id": "attempt"})
    assert not list(r._snapshot_dir.glob("*.tmp-*"))
    assert not list(r._snapshot_dir.glob(".publication-*"))
    assert source.exists()
    marker = target.with_suffix(".manifest.json")
    assert target.exists() == marker.exists() == (failed_fsync == 4)
    scan = await r.inventory()
    assert scan.complete, scan.errors
    if marker.exists():
        manifest = json.loads(marker.read_text())
        assert manifest["operation_id"] == "attempt"
        assert manifest["sha256"] == r._publication_digest(target)
        image = next(item for item in scan.resources if item.resource_id == str(target))
        assert image.state == "ready"


async def test_failed_commit_preserves_concurrently_created_target(
    tmp_path, monkeypatch
):
    r = make_runtime(tmp_path)
    source = r._disk_path("source")
    qcow(source)
    target = r._snapshot_dir / "target.qcow2"
    original = os.link

    def link(source_path, target_path):
        if target_path == target:
            target.write_bytes(b"another publisher owns this file")
        return original(source_path, target_path)

    monkeypatch.setattr(os, "link", link)
    with pytest.raises(FileExistsError):
        await r._publish_image(source, target, {"operation_id": "attempt"})
    assert target.read_bytes() == b"another publisher owns this file"
    assert not list(r._snapshot_dir.glob("*.tmp-*"))
    assert not list(r._snapshot_dir.glob(".publication-*"))
    assert source.exists()


@pytest.mark.parametrize("corruption", ["hash", "path", "bytes", "backing"])
async def test_clone_rejects_invalid_publication_before_allocating_guest(
    tmp_path, corruption
):
    r = make_runtime(tmp_path)
    disk = r._disk_path("source")
    qcow(disk)
    target = r._snapshot_dir / "published.qcow2"
    await r._publish_image(disk, target, {"operation_id": "capture"})
    marker = target.with_suffix(".manifest.json")
    manifest = json.loads(marker.read_text())
    if corruption == "bytes":
        target.chmod(0o600)  # publications are read-only, even for their owner
        with target.open("r+b") as stream:
            stream.seek(-1, 2)
            stream.write(b"!")
    elif corruption == "backing":
        target.unlink()
        qcow(target, disk)
        manifest.update(
            size_bytes=target.stat().st_size, sha256=r._publication_digest(target)
        )
        marker.write_text(json.dumps(manifest))
    else:
        key, invalid = {
            "hash": ("sha256", "bad"),
            "size": ("size_bytes", 0),
            "path": ("image_path", str(r._snapshot_dir / "foreign.qcow2")),
        }[corruption]
        marker.write_text(json.dumps({**manifest, key: invalid}))
    r._create_workspace_network = AsyncMock()
    with pytest.raises(RuntimeError, match=r"manifest|self-contained"):
        await r.create_workspace_from_image_instance(
            "published", WorkspaceConfig(workspace_id="clone", image="published")
        )
    assert not r._disk_path("clone").exists()
    r._create_workspace_network.assert_not_awaited()


async def test_slow_publication_fsync_keeps_event_loop_responsive_and_drains_cancel(
    tmp_path, monkeypatch
):
    r = make_runtime(tmp_path)
    source = r._disk_path("source")
    qcow(source)
    target = r._snapshot_dir / "target.qcow2"
    entered, release = threading.Event(), threading.Event()
    fsync = os.fsync

    def delayed(fd):
        entered.set()
        assert release.wait(5), "test did not release fsync"
        fsync(fd)

    monkeypatch.setattr(os, "fsync", delayed)
    task = asyncio.create_task(r._publish_image(source, target, {"operation_id": "op"}))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        # This timeout would fail if fsync ran directly on the event loop.
        await asyncio.wait_for(asyncio.sleep(0), 0.2)
        task.cancel()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    manifest = json.loads(target.with_suffix(".manifest.json").read_text())
    assert manifest["sha256"] == r._publication_digest(target)


async def test_overlay_publication_never_clobbers_a_racing_creator(tmp_path):
    r = make_runtime(tmp_path)
    bases = [tmp_path / "images" / f"base-{index}.qcow2" for index in range(2)]
    for base in bases:
        qcow(base)
    inspect = r._image_info
    ready = asyncio.Event()
    inspections = 0

    async def concurrent_info(path):
        nonlocal inspections
        info = await inspect(path)
        inspections += 1
        if inspections == 2:
            ready.set()
        await ready.wait()
        return info

    r._image_info = concurrent_info
    results = await asyncio.gather(
        *(
            r._create_overlay_disk("same", disk_size_gb=1, base_image=str(base))
            for base in bases
        ),
        return_exceptions=True,
    )
    winner = next(
        index
        for index, result in enumerate(results)
        if not isinstance(result, Exception)
    )
    assert isinstance(results[1 - winner], FileExistsError)
    info = await inspect(r._disk_path("same"))
    assert info["full-backing-filename"] == str(bases[winner])
    assert (await r.inventory()).complete


def test_cloud_cache_publication_preserves_concurrently_published_inode(
    tmp_path, monkeypatch
):
    from unittest.mock import MagicMock

    from src.runtime.qemu import disks

    r = make_runtime(tmp_path)
    target = tmp_path / "images" / "ubuntu-24.04-server-cloudimg-amd64.img"
    winner = []

    def publish_during_download(url, destination, *, timeout):
        target.write_bytes(b"another-validated-downloader")
        winner.append(target.stat().st_ino)
        destination.write(b"downloaded-image")

    monkeypatch.setattr(disks, "download", publish_during_download)
    monkeypatch.setattr(
        disks,
        "run_host_program",
        MagicMock(return_value=SimpleNamespace(stdout='{"format":"qcow2"}')),
    )
    assert r._ensure_ubuntu_cloud_image("24.04") == target
    assert target.stat().st_ino == winner[0]
    assert target.read_bytes() == b"another-validated-downloader"
    assert not list(target.parent.glob("*.tmp"))


async def test_slow_image_delete_fsync_is_drained_without_blocking_event_loop(
    tmp_path, monkeypatch
):
    r = make_runtime(tmp_path)
    source = r._disk_path("source")
    qcow(source)
    target = r._snapshot_dir / "published.qcow2"
    await r._publish_image(source, target, {"operation_id": "capture"})
    entered, release = threading.Event(), threading.Event()
    fsync = os.fsync

    def delayed(fd):
        entered.set()
        assert release.wait(5)
        fsync(fd)

    monkeypatch.setattr(os, "fsync", delayed)
    task = asyncio.create_task(r.delete_image_instance("published"))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        await asyncio.wait_for(asyncio.sleep(0), 0.2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not target.exists()
    assert not target.with_suffix(".manifest.json").exists()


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


async def test_capture_of_capture_has_no_backing_file(tmp_path):
    r = make_runtime(tmp_path)
    domain = MagicMock()
    domain.state.return_value = (libvirt.VIR_DOMAIN_SHUTOFF, 0)
    r._get_domain = lambda instance_id: domain

    first_disk = r._disk_dir / "source.qcow2"
    qcow(first_disk)
    first_id = str(uuid.uuid4())
    first = await r.create_image_instance(
        "source",
        "v1",
        image_instance_id=first_id,
        operation_id="op-1",
        credential_clean=True,
    )
    first_path = r._snapshot_dir / f"{first_id}.qcow2"
    assert first.image_ref == first_id
    assert not (await r._image_info(first_path)).get("backing-filename")

    child_disk = r._disk_dir / "child.qcow2"
    qcow(child_disk, first_path)
    child_info = await r._image_info(child_disk)
    assert child_info.get("backing-filename")

    second_id = str(uuid.uuid4())
    second = await r.create_image_instance(
        "child",
        "v2",
        image_instance_id=second_id,
        operation_id="op-2",
        credential_clean=True,
    )
    second_path = r._snapshot_dir / f"{second_id}.qcow2"
    published = await r._image_info(second_path)
    assert not published.get("backing-filename")
    assert not published.get("full-backing-filename")
    assert first_path.exists()
    assert json.loads(second_path.with_suffix(".manifest.json").read_text())[
        "self_contained"
    ]
    assert second.image_ref == second_id


async def killed_publisher(r, tmp_path, phase):
    operation_id, image_instance_id = str(uuid.uuid4()), str(uuid.uuid4())
    target = r._snapshot_dir / f"{image_instance_id}.qcow2"
    source = r._disk_path("source")
    qcow(source)
    await asyncio.to_thread(
        subprocess.run,
        ["qemu-io", "-c", "write -P 1 0 1M", str(source)],
        check=True,
        capture_output=True,
    )
    ready = tmp_path / "ready.json"
    # Use actual QEMU conversion with a tiny rate limit so SIGKILL reliably
    # interrupts its disk writes. Commit death is gated after marker linking.
    code = f"""
import asyncio, json, os, signal
from pathlib import Path
from unittest.mock import MagicMock
from src.runtime.qemu.runtime import QemuRuntime
r = object.__new__(QemuRuntime)
r._snapshot_dir = Path({str(r._snapshot_dir)!r})
r._disk_dir = Path({str(r._disk_dir)!r})
r._build_image_dir = Path({str(r._build_image_dir)!r})
target = Path({str(target)!r})
ready = Path({str(ready)!r})
original_spawn = asyncio.create_subprocess_exec
async def spawn(*args, **kwargs):
    if args[:2] == ('qemu-img', 'convert') and {phase!r} == 'convert':
        args = (*args[:2], '-r', '1', *args[2:])
        proc = await original_spawn(*args, **kwargs)
        ready.write_text(json.dumps({{'helper_pid': proc.pid}}))
        return proc
    return await original_spawn(*args, **kwargs)
asyncio.create_subprocess_exec = spawn
original_fsync = os.fsync
def fsync(fd):
    if {phase!r} == 'commit' and target.with_suffix('.manifest.json').exists():
        ready.write_text('{{}}')
        signal.pause()
    return original_fsync(fd)
os.fsync = fsync
asyncio.run(r._publish_image(Path({str(source)!r}), target, {{
    'operation_id': {operation_id!r}, 'image_instance_id': {image_instance_id!r},
}}))
"""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        code,
        cwd=str(RUNNER_ROOT),
        start_new_session=True,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stage = r._publication_stage(target, operation_id)
    try:

        async def wait_ready():
            while not ready.exists() or not (stage / "disk.part").exists():
                if process.returncode is not None:
                    _, stderr = await process.communicate()
                    raise AssertionError(stderr.decode())
                await asyncio.sleep(0.01)

        await asyncio.wait_for(wait_ready(), 10)
    finally:
        if process.returncode is None:
            os.killpg(process.pid, signal.SIGKILL)
        await process.wait()
    assert process.returncode == -signal.SIGKILL
    return (
        target,
        stage,
        {
            "operation_id": operation_id,
            "image_instance_id": image_instance_id,
            "image_path": str(target),
            "failure_event": "image_instance:failed",
        },
    )


@pytest.mark.parametrize("phase", ["convert", "commit"])
async def test_sigkill_publication_cleans_exact_staging_and_preserves_commit(
    tmp_path, phase
):
    r = make_runtime(tmp_path)
    target, stage, identity = await killed_publisher(r, tmp_path, phase)
    if phase == "convert":
        # Also cover a killed converter whose output header is unusable.
        (stage / "disk.part").write_bytes(b"truncated QCOW output")
    assert stage.exists()
    scan = await r.inventory()
    assert scan.complete, scan.errors
    other = r._snapshot_dir / "other.qcow2"
    await r._publish_image(r._disk_path("source"), other, {"operation_id": "other"})
    await r.delete_image_instance("other")
    assert not other.exists()
    committed_inode = target.stat().st_ino if target.exists() else None
    await r.recover_image_publication(identity)
    assert not stage.exists()
    assert target.exists() == (phase == "commit")
    if phase == "commit":
        assert target.stat().st_ino == committed_inode
        marker = json.loads(target.with_suffix(".manifest.json").read_text())
        assert marker["operation_id"] == identity["operation_id"]
        assert marker["sha256"] == r._publication_digest(target)
    else:
        await r._publish_image(
            r._disk_path("source"),
            target,
            {
                "operation_id": str(uuid.uuid4()),
                "image_instance_id": identity["image_instance_id"],
            },
        )
    assert (await r.inventory()).complete


@pytest.mark.parametrize(
    "change", ["inode", "identity", "dependent", "anchor_dependent"]
)
async def test_crash_cleanup_refuses_changed_ownership_or_physical_dependents(
    tmp_path, change
):
    r = make_runtime(tmp_path)
    image_instance_id, operation_id = str(uuid.uuid4()), str(uuid.uuid4())
    target = r._snapshot_dir / f"{image_instance_id}.qcow2"
    r._reserve_image_publication(
        target,
        {
            "operation_id": operation_id,
            "image_instance_id": image_instance_id,
        },
    )
    stage = r._publication_stage(target, operation_id)
    disk = stage / "disk.part"
    qcow(disk)
    if change == "inode":
        disk.unlink()
        qcow(disk)
    elif change == "identity":
        intent_file = stage / "intent.json"
        intent = json.loads(intent_file.read_text())
        intent_file.write_text(
            json.dumps({**intent, "operation_id": str(uuid.uuid4())})
        )
    else:
        qcow(
            r._disk_path("dependent"),
            stage / "disk.part.owner" if change == "anchor_dependent" else disk,
        )
    with pytest.raises(RuntimeError, match=r"ownership|identity|dependents"):
        await r.recover_image_publication(
            {
                "operation_id": operation_id,
                "image_instance_id": image_instance_id,
                "image_path": str(target),
                "failure_event": "image_instance:failed",
            }
        )
    assert disk.exists()
    assert stage.exists()


@pytest.mark.parametrize(
    "cut", ["mkdir", "intent_write", "outputs_removed", "empty_outputs"]
)
async def test_reservation_and_cleanup_crash_windows_do_not_strand_recovery(
    tmp_path, cut
):
    r = make_runtime(tmp_path)
    operation_id, image_instance_id = str(uuid.uuid4()), str(uuid.uuid4())
    target = r._snapshot_dir / f"{image_instance_id}.qcow2"
    stage = r._publication_stage(target, operation_id)
    if cut in {"mkdir", "intent_write"}:
        stage.mkdir()
        if cut == "intent_write":
            (stage / "intent.json").write_text('{"operation_id":')
    else:
        r._reserve_image_publication(
            target,
            {
                "operation_id": operation_id,
                "image_instance_id": image_instance_id,
            },
        )
        if cut == "outputs_removed":
            for name in (
                "disk.part",
                "manifest.part",
                "disk.part.owner",
                "manifest.part.owner",
            ):
                (stage / name).unlink()
        else:
            intent_path = stage / "intent.json"
            intent = json.loads(intent_path.read_text())
            intent.update(disk_identity=None, marker_identity=None)
            intent_path.write_text(json.dumps(intent))
            (stage / "disk.part.owner").unlink()
            (stage / "manifest.part.owner").unlink()
    identity = {
        "operation_id": operation_id,
        "image_instance_id": image_instance_id,
        "image_path": str(target),
        "failure_event": "image_instance:failed",
    }
    await r.recover_image_publication(identity)
    await r.recover_image_publication(identity)
    assert (await r.inventory()).complete
    assert not target.exists()
    if cut in {"intent_write", "outputs_removed"}:
        # Metadata without proven contents is retained, never guessed/deleted.
        assert (stage / "intent.json").exists()
    else:
        assert not stage.exists()


def _corrupt_keeping_size(path: Path) -> None:
    """Change one byte in place, as an overriding writer would, size unchanged."""
    path.chmod(0o600)
    with path.open("r+b") as stream:
        stream.seek(-1, 2)
        last = stream.read(1)
        stream.seek(-1, 2)
        stream.write(bytes([last[0] ^ 0xFF]))


async def test_publications_are_read_only_so_the_qemu_user_cannot_write_them(
    tmp_path,
):
    r = make_runtime(tmp_path)
    source = r._disk_path("source")
    qcow(source)
    r._build_image_dir.mkdir()
    for target in (
        r._build_image_dir / f"{uuid.uuid4()}.qcow2",
        r._snapshot_dir / "capture.qcow2",
    ):
        await r._publish_image(source, target, {"operation_id": str(target)})
        # libvirt chowns backing images to the QEMU user and keeps the mode.
        assert target.stat().st_mode & 0o777 == 0o400
    # The writable source disk keeps its mode.
    assert source.stat().st_mode & 0o200


async def test_commit_certifies_only_bytes_read_back_from_storage(
    tmp_path, monkeypatch
):
    from src.runtime.qemu import publication

    r = make_runtime(tmp_path)
    source = r._disk_path("source")
    qcow(source)
    target = r._snapshot_dir / "target.qcow2"
    dropped = []
    fadvise = os.posix_fadvise

    def spy(fd, offset, length, advice):
        dropped.append((os.fstat(fd).st_ino, offset, length, advice))
        return fadvise(fd, offset, length, advice)

    monkeypatch.setattr(os, "posix_fadvise", spy)
    manifest = await r._publish_image(source, target, {"operation_id": "ok"})
    # The second pass ran on the flushed target after dropping its cached pages.
    assert (target.stat().st_ino, 0, 0, os.POSIX_FADV_DONTNEED) in dropped
    digest = hashlib.sha256(await asyncio.to_thread(target.read_bytes)).hexdigest()
    assert manifest["sha256"] == digest

    # Storage returning other bytes than the converter wrote fails the commit
    # instead of publishing a marker that a later inventory must reject.
    monkeypatch.setattr(publication, "sha256_digest", lambda stream: "0" * 64)
    lost = r._snapshot_dir / "lost.qcow2"
    with pytest.raises(RuntimeError, match="differ after the flush"):
        await r._publish_image(source, lost, {"operation_id": "lost"})
    assert not lost.exists()
    assert not lost.with_suffix(".manifest.json").exists()
    assert not list(r._snapshot_dir.glob(".publication-*"))
    scan = await r.inventory()
    assert scan.complete, scan.errors
    ready = {item.resource_id for item in scan.resources if item.state == "ready"}
    assert str(target) in ready


async def test_valid_publication_stays_ready_across_restarts_and_eviction(tmp_path):
    r = make_runtime(tmp_path)
    source = r._disk_path("source")
    qcow(source)
    r._build_image_dir.mkdir()
    target = r._build_image_dir / f"{uuid.uuid4()}.qcow2"
    await r._publish_image(source, target, {"operation_id": "build"})
    for _restart in range(2):
        fd = os.open(target, os.O_RDONLY)
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(fd)
        # A restarted runner starts with an empty digest cache.
        r._publication_hash_cache.clear()
        scan = await r.inventory()
        assert scan.complete, scan.errors
        image = next(i for i in scan.resources if i.resource_id == str(target))
        assert image.state == "ready"
        assert "diagnostic_code" not in image.metadata


async def test_inventory_reports_a_mismatched_publication_once_with_evidence(
    tmp_path,
):
    from structlog.testing import capture_logs

    r = make_runtime(tmp_path)
    source = r._disk_path("source")
    qcow(source)
    target = r._snapshot_dir / "published.qcow2"
    manifest = await r._publish_image(source, target, {"operation_id": "capture"})
    _corrupt_keeping_size(target)
    with capture_logs() as logs:
        for _scan in range(2):
            scan = await r.inventory()
            image = next(i for i in scan.resources if i.resource_id == str(target))
            assert image.metadata["diagnostic_code"] == "invalid_publication"
            assert image.state != "ready"
    warnings = [e for e in logs if e["event"] == "image_publication_invalid"]
    assert len(warnings) == 1
    assert warnings[0]["path"] == str(target)
    assert manifest["sha256"] in warnings[0]["reason"]
    assert r._publication_digest(target) in warnings[0]["reason"]
    assert warnings[0]["size"] == target.stat().st_size

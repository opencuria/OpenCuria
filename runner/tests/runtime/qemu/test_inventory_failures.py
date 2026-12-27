"""What makes a storage inventory incomplete, and what is a runner bug instead.

Deletion and cleanup act only on complete scans, so every listing or image
failure the scan expects must leave it incomplete; anything else propagates to
the callers' boundaries instead of passing for an ordinary storage problem.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock

import libvirt
import pytest
from structlog.testing import capture_logs

from src.runtime.base import RuntimeInventory
from src.runtime.json_values import JsonObject
from src.runtime.qemu.inventory import disk_sources
from tests.support.qemu import ScratchRuntime, make_runtime, qcow, source_domain
from tests.support.waiting import eventually


def domain_xml(*sources: str) -> str:
    disks = "".join(f"<disk><source {source}/></disk>" for source in sources)
    return f"<domain><devices>{disks}</devices></domain>"


def test_disk_sources_are_the_absolute_file_backed_disks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    xml = domain_xml(
        "file='/srv/disk.qcow2'",
        "file='relative.qcow2'",
        "protocol='rbd' name='pool/image'",
        "dev='/dev/sdb'",
    )
    assert disk_sources(xml) == [
        Path("/srv/disk.qcow2"),
        tmp_path / "relative.qcow2",
    ]
    assert disk_sources("<domain/>") == []


def scratch(tmp_path: Path) -> tuple[ScratchRuntime, Path]:
    """A runtime whose disk directory holds one readable qcow2 disk."""
    r = make_runtime(tmp_path)
    disk = (r._disk_dir / "listed.qcow2").absolute()
    qcow(disk)
    return r, disk


def resource_ids(scan: RuntimeInventory) -> set[str]:
    return {resource.resource_id for resource in scan.resources}


@pytest.mark.parametrize(
    "failure", ["libvirt offline", "disk missing", "xml entities", "xml malformed"]
)
async def test_a_failed_listing_leaves_the_scan_incomplete(tmp_path, failure):
    """libvirt, storage and domain XML failures while listing."""
    r, disk = scratch(tmp_path)
    workspace_id = str(uuid.uuid4())
    domain = source_domain(r, workspace_id, r._disk_path(workspace_id).absolute())
    if failure == "libvirt offline":
        r.conn.listAllDomains.side_effect = libvirt.libvirtError("offline")
    elif failure == "xml entities":
        domain.XMLDesc.return_value = (
            '<!DOCTYPE domain [<!ENTITY e "x">]>' + domain_xml(f"file='{disk}'")
        )
    elif failure == "xml malformed":
        domain.XMLDesc.return_value = "<domain><devices>"
    # "disk missing": the workspace domain's own disk was never created.
    scan = await r.inventory()
    assert not scan.complete
    assert scan.errors == ["Runtime/directory enumeration failed"]
    # What was listed before the failure is still inspected and reported.
    assert str(disk) in resource_ids(scan)


async def test_guests_of_others_are_listed_with_their_state(tmp_path):
    r, disk = scratch(tmp_path)
    r.conn.listAllDomains.return_value = []
    for name, state in (
        ("runs", libvirt.VIR_DOMAIN_RUNNING),
        ("rests", libvirt.VIR_DOMAIN_SHUTOFF),
    ):
        foreign = MagicMock()
        foreign.name.return_value = name
        foreign.XMLDesc.return_value = domain_xml(f"file='{disk}'")
        foreign.state.return_value = (state, 0)
        r.conn.listAllDomains.return_value.append(foreign)
    scan = await r.inventory()
    assert scan.complete
    assert {
        each.resource_id: (each.state, each.dependencies)
        for each in scan.resources
        if each.kind == "foreign_reference"
    } == {
        "foreign-domain:runs": ("running", [str(disk)]),
        "foreign-domain:rests": ("stopped", [str(disk)]),
    }
    assert scan.foreign_resource_count == 2


@pytest.mark.parametrize("failure", ["state answer", "connection bug"])
async def test_unexpected_listing_errors_propagate(tmp_path, failure):
    r, disk = scratch(tmp_path)
    domain = source_domain(r, str(uuid.uuid4()), disk)
    if failure == "state answer":
        domain.state.return_value = None
        expected: type[Exception] = TypeError
    else:
        r.conn.listAllDomains.side_effect = AttributeError("no listAllDomains")
        expected = AttributeError
    with pytest.raises(expected):
        await r.inventory()


def altered_info(
    r: ScratchRuntime, target: Path, alter: Callable[[JsonObject], JsonObject]
) -> None:
    """Let ``qemu-img info`` of *target* answer *alter* (its real answer)."""
    inspect = r._image_info

    async def image_info(path: Path) -> JsonObject:
        info = await inspect(path)
        return alter(info) if path == target else info

    r._image_info = image_info


async def published(r: ScratchRuntime, disk: Path) -> Path:
    target = (r._snapshot_dir / "published.qcow2").absolute()
    await r._publish_image(disk, target, {"operation_id": "publication"})
    assert (await r.inventory()).complete
    return target


@pytest.mark.parametrize(
    "failure",
    [
        "symlinked disk",
        "referenced disk missing",
        "qemu-img failed",
        "backing file not text",
        "published size missing",
        "published size null",
    ],
)
async def test_a_failed_image_inspection_leaves_the_scan_incomplete(tmp_path, failure):
    """Unreadable or symlinked files, qemu-img failures, missing fields."""
    r, disk = scratch(tmp_path)
    failed = disk
    if failure == "symlinked disk":
        failed = (r._disk_dir / "link.qcow2").absolute()
        failed.symlink_to(disk)
    elif failure == "referenced disk missing":
        failed = tmp_path / "gone.qcow2"
        foreign = MagicMock()
        foreign.name.return_value = "foreign"
        foreign.XMLDesc.return_value = domain_xml(f"file='{failed}'")
        r.conn.listAllDomains.return_value = [foreign]
    elif failure == "qemu-img failed":
        with disk.open("r+b") as stream:
            stream.truncate(80)
    elif failure == "backing file not text":
        altered_info(r, disk, lambda info: {**info, "backing-filename": 5})
    else:
        failed = await published(r, disk)
        value = {"published size null": {"virtual-size": None}}.get(failure, {})
        altered_info(
            r,
            failed,
            lambda info: {
                **{k: v for k, v in info.items() if k != "virtual-size"},
                **value,
            },
        )
    scan = await r.inventory()
    assert not scan.complete
    assert scan.errors == ["Image inspection failed: " + str(failed)]
    # The failed image stays visible; deletion never treats it as absent.
    assert str(failed) in resource_ids(scan)


async def test_unexpected_image_inspection_errors_propagate(tmp_path):
    r, disk = scratch(tmp_path)

    def bug(info: JsonObject) -> JsonObject:
        raise AttributeError("inspector bug")

    altered_info(r, disk, bug)
    with pytest.raises(AttributeError, match="inspector bug"):
        await r.inventory()


async def test_a_stopping_runner_does_not_wait_for_large_images(tmp_path) -> None:
    r, _disk = scratch(tmp_path)
    for name in ("one", "two"):
        image = (r._snapshot_dir / f"{name}.qcow2").absolute()
        qcow(image)
        # Sparse, but reading all of it takes longer than the test waits.
        os.truncate(image, 1 << 36)
        size = image.stat().st_size
        marker = {"image_path": str(image), "size_bytes": size, "sha256": "0" * 64}
        image.with_suffix(".manifest.json").write_text(json.dumps(marker))
    scanning = asyncio.create_task(r.inventory())
    lock = r._publication_hash_lock = threading.Lock()
    r._publication_hash_cache = {}
    await eventually(lock.locked, timeout=10)

    scanning.cancel()
    r.stop_inspections()

    with capture_logs() as logs, pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(scanning, 10)
    # Nothing was found out about the images.
    assert not logs

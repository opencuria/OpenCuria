"""Concurrent provisioning with real QCOW2/ISO tools and libvirt's test driver."""

import asyncio
import contextlib
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import libvirt
import pytest
from defusedxml.ElementTree import fromstring as parse_xml
from pydantic import ValidationError

from src.config import RunnerSettings
from src.runtime.base import ImageBuild
from src.runtime.diagnostics import OperationRejectedError
from src.runtime.qemu.network_filter import workspace_bridge_name
from src.runtime.qemu.runtime import QemuRuntime
from tests.support.qemu import build, make_runtime, xml_attr
from tests.support.ssh_guest import ended_stream, mark_of


async def test_parallel_builds_have_distinct_networks_and_inventory_stays_available(
    builder,
):
    r = builder
    entered, release = asyncio.Event(), asyncio.Event()
    instances = []

    async def provision(instance_id, command, progress):
        instances.append(instance_id)
        if len(instances) == 2:
            entered.set()
        await release.wait()

    r._stream_ssh_process.side_effect = provision
    first, second = build(r), build(r)
    try:
        await asyncio.wait_for(entered.wait(), 10)
        assert len(set(instances)) == 2
        networks = [
            parse_xml(
                r._libvirt_conn()
                .networkLookupByName(r._workspace_network_name(instance_id))
                .XMLDesc(0)
            )
            for instance_id in instances
        ]
        assert len({n.findtext("name") for n in networks}) == 2
        gateways = {xml_attr(n, "ip", "address") for n in networks}
        assert len(gateways) == 2
        # Bridges carry their /30 block, never a truncated instance ID.
        assert {xml_attr(n, "bridge", "name") for n in networks} == {
            workspace_bridge_name(gateway) for gateway in gateways
        }
        for network in networks:
            assert xml_attr(network, "dns", "enable") == "yes"
            assert xml_attr(network, "dns", "forwardPlainNames") == "yes"
            assert network.findall("dns/forwarder") == []
        scan = await asyncio.wait_for(r.inventory(), 5)
        assert scan.complete, scan.errors
        assert len([i for i in scan.resources if i.kind == "workspace"]) == 2
    finally:
        release.set()
        results = await asyncio.gather(first, second)
    for result in results:
        target = r._managed_image_path(result["image_path"])
        manifest = json.loads(target.with_suffix(".manifest.json").read_text())
        assert manifest["kind"] == "build"
        assert manifest["self_contained"]
        assert manifest["virtual_size_bytes"] == 1024**3
        assert manifest["min_disk_size_gb"] == 1
        assert result["virtual_size_bytes"] == 1024**3
        assert result["min_disk_size_gb"] == 1
        assert not (await r._image_info(target)).get("backing-filename")
    assert r._libvirt_conn().listAllDomains(0) == []
    assert not any(
        n.name().startswith("opencuria-ws-")
        for n in r._libvirt_conn().listAllNetworks(0)
    )
    assert list(r._disk_dir.iterdir()) == []


async def test_one_failed_build_is_cleaned_without_aborting_another(builder):
    r = builder
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def provision(instance_id, command, progress):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            await release.wait()
        else:
            raise RuntimeError("provisioning failed")

    r._stream_ssh_process.side_effect = provision
    good = build(r)
    await asyncio.wait_for(entered.wait(), 5)
    bad = build(r)
    try:
        with pytest.raises(RuntimeError, match="provisioning failed"):
            await asyncio.wait_for(bad, 10)
        assert len(r._libvirt_conn().listAllDomains(0)) == 1
    finally:
        release.set()
        await good
    assert r._libvirt_conn().listAllDomains(0) == []
    assert list(r._disk_dir.iterdir()) == []


async def test_caller_cancellation_drains_build_and_cleanup_without_global_lock(
    builder,
):
    r = builder
    entered, release = asyncio.Event(), asyncio.Event()

    async def provision(*args):
        entered.set()
        await release.wait()

    r._stream_ssh_process.side_effect = provision
    task = build(r)
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    try:
        scan = await asyncio.wait_for(r.inventory(), 5)
        assert scan.complete
        assert not task.done()
        task.cancel()
        scan = await asyncio.wait_for(r.inventory(), 5)
        assert scan.complete
        assert not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert r._libvirt_conn().listAllDomains(0) == []
    assert list(r._disk_dir.iterdir()) == []


def test_backend_build_path_is_managed_without_cache_override(tmp_path):
    r = object.__new__(QemuRuntime)
    r._snapshot_dir = tmp_path / "snapshots"
    target = f"/var/lib/opencuria/base-images/{uuid.uuid4()}.qcow2"
    assert str(r._managed_image_path(target)) == target
    for invalid in (
        "/var/lib/opencuria/base-images/../disks/vm.qcow2",
        "/var/lib/opencuria/base-images-foreign/image.qcow2",
    ):
        with pytest.raises(
            ValueError, match=r"Image outside managed storage|Invalid image path"
        ):
            r._managed_image_path(invalid)


async def test_build_budget_queues_guests_and_uses_separate_cpu_ram(builder):
    r = builder
    r._settings.qemu_build_concurrency = 1
    r._settings.qemu_build_vcpus = 1
    r._settings.qemu_build_memory_mb = 1024
    entered, release = asyncio.Event(), asyncio.Event()
    domains = []

    async def provision(instance_id, command, progress):
        domain = r._get_domain(instance_id)
        domains.append(domain)
        assert domain.info()[1] == 1024 * 1024
        assert domain.maxVcpus() == 1
        entered.set()
        await release.wait()

    r._stream_ssh_process.side_effect = provision
    first = build(r)
    await asyncio.wait_for(entered.wait(), 5)
    second = build(r)
    try:
        await asyncio.sleep(0.03)
        assert len(domains) == 1
        assert len(r._libvirt_conn().listAllDomains(0)) == 1
        assert r._resolve_build_base_image.call_count == 1
    finally:
        release.set()
        await asyncio.gather(first, second)
    assert len(domains) == 2
    assert r._libvirt_conn().listAllDomains(0) == []


def test_build_budget_rejects_non_positive_values():
    for field in (
        "qemu_build_vcpus",
        "qemu_build_memory_mb",
        "qemu_build_concurrency",
        "qemu_build_queue_timeout",
        "qemu_build_script_timeout",
    ):
        with pytest.raises(ValidationError):
            RunnerSettings.model_validate({field: 0})


class _ProbeSSH:
    """Guest SSH whose commands complete with *outcome*'s results in turn."""

    def __init__(self, outcome: AsyncMock) -> None:
        self._outcome = outcome
        self.commands: list[str] = []
        self.opened: list[SimpleNamespace] = []

    async def create_process(self, command: str, *, encoding: None) -> SimpleNamespace:
        self.commands.append(command)
        outcome = await self._outcome()
        output = f"noise of a login shell\n{mark_of(command)}{outcome.stdout}"
        process = SimpleNamespace(
            stdout=ended_stream(output.encode()),
            stderr=ended_stream(),
            exit_status=outcome.exit_status,
            wait=AsyncMock(),
            close=MagicMock(),
        )
        self.opened.append(process)
        return process


async def test_cloud_init_readonly_probe_retries_running_and_ssh_restart(
    tmp_path, monkeypatch
):
    from src.runtime.qemu import ssh as qemu_ssh

    r = make_runtime(tmp_path)
    ssh = _ProbeSSH(
        AsyncMock(
            side_effect=[
                SimpleNamespace(exit_status=0, stdout='{"status":"running"}'),
                OSError("cloud-init restarted SSH"),
                SimpleNamespace(exit_status=2, stdout='{"status":"done","errors":[]}'),
            ]
        )
    )
    r._get_ssh = AsyncMock(return_value=ssh)
    monkeypatch.setattr(qemu_ssh.asyncio, "sleep", AsyncMock())
    await r._wait_for_cloud_init("build")
    probes = [command.rpartition("; ")[2] for command in ssh.commands]
    assert probes == ["cloud-init status --format=json"] * 3
    # Each probe that opened waited without check and closed its channel.
    assert len(ssh.opened) == 2
    for process in ssh.opened:
        process.wait.assert_awaited_once_with(check=False)
        process.close.assert_called_once_with()


@pytest.mark.parametrize(
    "status",
    [
        SimpleNamespace(exit_status=1, stdout='{"status":"error"}'),
        SimpleNamespace(exit_status=0, stdout='{"status":"disabled"}'),
        SimpleNamespace(exit_status=0, stdout='{"status":"done","errors":["failure"]}'),
        SimpleNamespace(exit_status=None, stdout='{"status":"done"}'),
        SimpleNamespace(exit_status=0, stdout="invalid-json"),
    ],
)
async def test_cloud_init_rejects_failed_unknown_and_invalid_completion(
    tmp_path, status
):
    r = make_runtime(tmp_path)
    ssh = _ProbeSSH(AsyncMock(return_value=status))
    r._get_ssh = AsyncMock(return_value=ssh)
    with pytest.raises(RuntimeError, match="cloud-init"):
        await r._wait_for_cloud_init("build")


async def test_cloud_init_wait_is_bounded_and_failed_build_never_runs_script(builder):
    r = builder
    # Exercise the real gate against a guest that never finishes bootstrap.
    r._settings.qemu_cloud_init_timeout = 0.02
    from src.runtime.qemu.runtime import QemuRuntime

    r._wait_for_cloud_init = QemuRuntime._wait_for_cloud_init.__get__(r)
    ssh = _ProbeSSH(
        AsyncMock(
            return_value=SimpleNamespace(exit_status=0, stdout='{"status":"running"}')
        )
    )
    r._get_ssh = AsyncMock(return_value=ssh)
    with pytest.raises(RuntimeError, match="did not complete"):
        await asyncio.wait_for(build(r), 3)
    r._stream_ssh_process.assert_not_awaited()
    r.put_archive.assert_not_awaited()
    assert r._libvirt_conn().listAllDomains(0) == []
    assert not r._build_image_dir.exists() or not list(r._build_image_dir.iterdir())


def _queue_build(r, *, operation_id=None, progress_callback=None):
    """Issue one independently identifiable physical build."""
    image_id = str(uuid.uuid4())
    return asyncio.create_task(
        r.build_image(
            ImageBuild(
                base_distro="ubuntu:24.04",
                init_script="#!/bin/bash\ntrue\n",
                image_path=str(r._build_image_dir / f"{image_id}.qcow2"),
                operation_id=operation_id or str(uuid.uuid4()),
                image_instance_id=image_id,
            ),
            progress_callback,
        )
    )


@contextlib.asynccontextmanager
async def _occupied_build_slot(r):
    """Hold the only configured build slot with one running guest."""
    r._settings.qemu_build_concurrency = 1
    entered, release = asyncio.Event(), asyncio.Event()

    async def provision(*args):
        entered.set()
        await release.wait()

    r._stream_ssh_process.side_effect = provision
    first = build(r)
    try:
        await asyncio.wait_for(entered.wait(), 3)
        yield
    finally:
        release.set()
        await first


async def test_build_slot_wait_cancel_never_starts_second_guest(builder):
    r = builder
    second = None
    async with _occupied_build_slot(r):
        try:
            second = build(r)
            await asyncio.sleep(0.02)
            second.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(second, 2)
            assert len(r._libvirt_conn().listAllDomains(0)) == 1
        finally:
            if second is not None and not second.done():
                await second
    assert r._stream_ssh_process.await_count == 1
    assert r._build_semaphore._value == 1


async def test_build_queue_timeout_is_known_failure_without_allocation(builder):
    r = builder
    r._settings.qemu_build_queue_timeout = 0.025
    async with _occupied_build_slot(r):
        with pytest.raises(OperationRejectedError, match="queue timed out") as error:
            await asyncio.wait_for(build(r), 2)
        assert error.value.code == "build_queue_timeout"
        assert len(r._libvirt_conn().listAllDomains(0)) == 1
        assert r._resolve_build_base_image.call_count == 1
    assert r._build_semaphore._value == 1
    assert not r._libvirt_conn().listAllDomains(0)


async def test_build_does_not_retry_unknown_libvirt_failure(builder):
    r = builder
    r._prepare_build_instance = AsyncMock(
        side_effect=libvirt.libvirtError("connection lost after allocation")
    )
    r._cleanup_build_instance = AsyncMock()
    with pytest.raises(libvirt.libvirtError, match="connection lost"):
        await asyncio.wait_for(build(r), 3)
    assert r._prepare_build_instance.await_count == 1
    assert r._cleanup_build_instance.await_count == 1
    r._stream_ssh_process.assert_not_awaited()


async def test_build_guest_identity_matches_operation(builder):
    r = builder
    operation_id = str(uuid.uuid4()).upper()
    await asyncio.wait_for(_queue_build(r, operation_id=operation_id), 5)
    instance_id, script = r._stream_ssh_process.await_args.args[:2]
    assert instance_id == f"image-build-{operation_id.lower()}"
    assert script == "sudo -E bash /tmp/opencuria-image-build.sh"
    assert not r._libvirt_conn().listAllDomains(0)


async def test_build_invalid_operation_identity_has_no_effects(builder):
    r = builder
    for operation_id in (None, "", "not-a-uuid", "../../guest"):
        with pytest.raises(ValueError, match="valid operation UUID"):
            await r.build_image(
                ImageBuild(
                    base_distro="ubuntu:24.04",
                    init_script="true",
                    image_path=str(r._build_image_dir / f"{uuid.uuid4()}.qcow2"),
                    operation_id=operation_id,
                    image_instance_id=str(uuid.uuid4()),
                )
            )
    r._resolve_build_base_image.assert_not_called()
    assert not r._libvirt_conn().listAllDomains(0)
    assert list(r._disk_dir.iterdir()) == []


async def test_build_queue_progress_failure_does_not_allocate(builder):
    r = builder
    callback = AsyncMock(side_effect=ConnectionError("progress delivery unavailable"))
    async with _occupied_build_slot(r):
        with pytest.raises(ConnectionError, match="delivery unavailable"):
            await asyncio.wait_for(_queue_build(r, progress_callback=callback), 2)
        assert len(r._libvirt_conn().listAllDomains(0)) == 1
        assert r._resolve_build_base_image.call_count == 1
    assert r._build_semaphore._value == 1


async def test_build_cancel_during_effect_drains_and_releases_slot(builder):
    r = builder
    r._settings.qemu_build_concurrency = 1
    entered, release = asyncio.Event(), asyncio.Event()

    async def provision(*args):
        entered.set()
        await release.wait()

    r._stream_ssh_process.side_effect = provision
    first = build(r)
    await asyncio.wait_for(entered.wait(), 3)
    first.cancel()
    first.cancel()
    second = build(r)
    try:
        await asyncio.sleep(0.02)
        assert not first.done()
        assert len(r._libvirt_conn().listAllDomains(0)) == 1
        assert r._stream_ssh_process.await_count == 1
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        await asyncio.wait_for(second, 5)
    assert r._build_semaphore._value == 1
    assert not r._libvirt_conn().listAllDomains(0)


@pytest.mark.parametrize("stage", ["upload", "script"])
async def test_hanging_recipe_fails_cleans_guest_and_releases_build_slot(
    builder, stage
):
    from tests.support.qemu import build

    r = builder
    r._settings.qemu_build_script_timeout = 0.025
    r._settings.qemu_build_concurrency = 1
    entered = asyncio.Event()

    async def hang(*args):
        entered.set()
        await asyncio.Event().wait()

    operation = r.put_archive if stage == "upload" else r._stream_ssh_process
    operation.side_effect = hang
    with pytest.raises(RuntimeError, match="execution limit"):
        await asyncio.wait_for(build(r), timeout=5)
    assert entered.is_set()
    assert r._libvirt_conn().listAllDomains(0) == []
    assert list(r._disk_dir.iterdir()) == []
    assert not list(r._build_image_dir.iterdir())
    assert not r._build_semaphore.locked()
    operation.side_effect = None
    r._settings.qemu_build_script_timeout = 5
    result = await asyncio.wait_for(build(r), timeout=10)
    assert await asyncio.to_thread(Path(str(result["image_path"])).exists)

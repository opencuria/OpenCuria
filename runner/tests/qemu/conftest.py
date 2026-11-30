"""Fixtures for QEMU runtime tests against libvirt's isolated test driver."""

from __future__ import annotations

import shutil
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import libvirt
import pytest

from tests.support.qemu import make_runtime, qcow


@pytest.fixture
def builder(tmp_path, monkeypatch):
    """A runtime on libvirt's test driver, never the host's domains."""
    if not all(shutil.which(tool) for tool in ("qemu-img", "genisoimage")):
        pytest.skip("requires qemu-img and genisoimage")
    connection = libvirt.open("test:///default")
    # The test driver does not emulate UEFI/NVRAM, unlike the QEMU driver.
    undefine = libvirt.virDomain.undefineFlags
    monkeypatch.setattr(
        libvirt.virDomain,
        "undefineFlags",
        lambda domain, flags: undefine(
            domain, flags & ~libvirt.VIR_DOMAIN_UNDEFINE_NVRAM
        ),
    )
    for domain in connection.listAllDomains(0):
        if domain.isActive():
            domain.destroy()
        domain.undefine()
    r = make_runtime(tmp_path)
    r._settings = SimpleNamespace(
        qemu_image_cache_dir=str(tmp_path / "images"),
        qemu_disk_size_gb=1,
        qemu_vcpus=1,
        qemu_memory_mb=128,
    )
    r._ssh_states = {}
    r._host_key_cache = {}
    r._libvirt_conn = lambda: connection
    # The test driver has no nwfilter support; test_network_filter covers it.
    r._sync_workspace_filter = MagicMock()
    r._get_ssh_public_key = MagicMock(return_value="ssh-ed25519 test")
    base = tmp_path / "images" / "ubuntu.img"
    qcow(base)
    r._resolve_build_base_image = MagicMock(return_value=base)
    r._wait_for_ssh = AsyncMock()
    r._wait_for_cloud_init = AsyncMock()
    r.put_archive = AsyncMock()
    r._stream_ssh_process = AsyncMock()
    yield r
    connection.close()

"""Guest disks: overlays on verified bases, cached cloud images, seed ISOs."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.runtime import diagnostics
from src.runtime.diagnostics import OperationRejectedError
from src.runtime.qemu import disks as qemu_disks
from src.runtime.qemu.host_commands import host_program, run_host_program
from src.runtime.qemu.storage import FILE_MODE, IMAGE_FILE_MODE
from tests.support.qemu import host_tools, make_runtime, qcow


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


#: Creates an overlay and is killed where it calls the function named last.
_KILLED = """
import asyncio, os, signal, sys
from pathlib import Path
from tests.support.qemu import make_runtime

def die(*_args, **_options):
    os.kill(os.getpid(), signal.SIGKILL)

root = Path(sys.argv[1])
(root / "killed").mkdir()
runtime = make_runtime(root / "killed")
runtime._disk_dir = root / "disks"
setattr(*{"link": (os, "link"), "unlink": (Path, "unlink")}[sys.argv[2]], die)
base = str(root / "images" / "base.qcow2")
asyncio.run(runtime._create_overlay_disk("guest", disk_size_gb=1, base_image=base))
"""


@pytest.mark.parametrize(
    ("killed_at", "left"), [("link", [False]), ("unlink", [True, False])]
)
async def test_a_guest_owns_what_a_kill_left_of_its_new_disk(tmp_path, killed_at, left):
    r = make_runtime(tmp_path)
    r._ssh_states, r._host_key_cache = {}, {}
    r._destroy_workspace_network = AsyncMock()
    r.conn.listAllNetworks.return_value = []
    r._get_domain = MagicMock(side_effect=RuntimeError("not defined"))
    qcow(tmp_path / "images" / "base.qcow2")
    qcow(r._disk_path("guest2"))
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _KILLED, str(tmp_path), killed_at
    )
    assert await process.wait() == -signal.SIGKILL
    disk = r._disk_path("guest")
    files = sorted(r._disk_dir.glob("guest.*"))
    assert [path == disk for path in files] == left
    assert not await r.workspace_removed("guest")

    await r.remove_workspace("guest")
    assert await r.workspace_removed("guest")
    assert list(r._disk_dir.iterdir()) == [r._disk_path("guest2")]


async def test_a_start_removes_the_downloads_a_kill_interrupted(tmp_path):
    r = make_runtime(tmp_path)
    r._sync_guest_isolation = MagicMock()
    images, media = tmp_path / "images", tmp_path / "images" / "windows"
    media.mkdir()
    kept = [images / "ubuntu.img", media / "windows.iso", media / "windows.base.json"]
    for path in kept:
        path.touch()
    for path in kept:
        path.with_name(f"{path.name}.0123abcd.tmp").touch()
    await r.prepare_host()
    assert sorted(path for path in images.rglob("*") if path.is_file()) == sorted(kept)
    r._sync_guest_isolation.assert_called_once_with()


@pytest.fixture
def permissive_umask() -> Iterator[None]:
    """New files would be world-readable: only an explicit chmod narrows them."""
    previous = os.umask(0o022)
    yield
    os.umask(previous)


def _qemu_info(path: Path) -> dict[str, object]:
    return json.loads(
        run_host_program(
            [host_program("qemu-img"), "info", "--output=json", str(path)], timeout=30
        ).stdout
    )


@pytest.mark.usefixtures("permissive_umask")
async def test_an_overlay_is_a_private_qcow2_on_its_absolute_base(tmp_path):
    r = make_runtime(tmp_path)
    base = tmp_path / "images" / "base.qcow2"
    qcow(base)

    disk = await r._create_overlay_disk("ws1", disk_size_gb=1, base_image=str(base))

    info = _qemu_info(disk)
    assert (info["format"], info["backing-filename"]) == ("qcow2", str(base))
    assert info["virtual-size"] == 1024**3
    assert stat.S_IMODE(disk.stat().st_mode) == FILE_MODE
    assert [path.name for path in disk.parent.iterdir()] == [disk.name]


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("no base", diagnostics.IMAGE_UNAVAILABLE),
        ("missing base", diagnostics.IMAGE_UNAVAILABLE),
        ("raw base", diagnostics.IMAGE_INVALID),
        ("existing disk", diagnostics.WORKSPACE_EXISTS),
        ("too small", diagnostics.DISK_BELOW_IMAGE_MINIMUM),
    ],
)
async def test_overlay_refusals_come_before_any_write(tmp_path, case, code):
    r = make_runtime(tmp_path)
    base = tmp_path / "images" / "base.qcow2"
    qcow(base)
    size = 1
    if case == "raw base":
        base = tmp_path / "images" / "base.raw"
        base.write_bytes(b"\0" * 4096)
    elif case == "missing base":
        base = tmp_path / "images" / "gone.qcow2"
    elif case == "existing disk":
        r._disk_path("ws1").write_bytes(b"in use")
    elif case == "too small":
        size = 0
    disks_before = sorted(path.name for path in r._disk_dir.iterdir())

    with pytest.raises(OperationRejectedError) as refused:
        await r._create_overlay_disk(
            "ws1", disk_size_gb=size, base_image="" if case == "no base" else str(base)
        )

    assert refused.value.code == code
    assert sorted(path.name for path in r._disk_dir.iterdir()) == disks_before


@pytest.mark.parametrize(
    ("distro", "message"),
    [
        ("debian:12", "Unsupported QEMU base distro 'debian:12'"),
        ("", "Unsupported QEMU base distro 'unknown'"),
        ("ubuntu:latest", "Unsupported Ubuntu base distro 'latest'"),
        ("ubuntu:24.4", "Unsupported Ubuntu base distro '24.4'"),
    ],
)
def test_only_ubuntu_release_versions_are_build_bases(tmp_path, distro, message):
    with pytest.raises(RuntimeError, match=re.escape(message)):
        make_runtime(tmp_path)._resolve_build_base_image(distro)


def _cached(tmp_path: Path) -> Path:
    return tmp_path / "images" / "ubuntu-24.04-server-cloudimg-amd64.img"


def test_a_valid_cached_cloud_image_is_used_without_downloading(tmp_path, monkeypatch):
    r = make_runtime(tmp_path)
    qcow(_cached(tmp_path))
    monkeypatch.setattr(qemu_disks, "download", MagicMock(side_effect=AssertionError))

    assert r._resolve_build_base_image(" Ubuntu:24.04 ") == _cached(tmp_path)


@pytest.mark.parametrize("kind", ["symlink", "raw", "backed"])
def test_an_unsafe_cached_cloud_image_is_refused_and_kept(tmp_path, kind):
    r = make_runtime(tmp_path)
    cached = _cached(tmp_path)
    other = tmp_path / "images" / "other.qcow2"
    qcow(other)
    if kind == "symlink":
        cached.symlink_to(other)
    elif kind == "raw":
        cached.write_bytes(b"\0" * 4096)
    else:
        qcow(cached, backing=other)

    with pytest.raises(RuntimeError, match=r"Symlink cloud image refused|invalid"):
        r._resolve_build_base_image("ubuntu:24.04")
    assert cached.is_symlink() or cached.exists()


@pytest.mark.usefixtures("permissive_umask")
def test_a_downloaded_cloud_image_is_validated_then_published(tmp_path, monkeypatch):
    r = make_runtime(tmp_path)
    source = tmp_path / "source.qcow2"
    qcow(source)
    urls: list[str] = []

    def fake_download(url: str, target: BinaryIO, *, timeout: float) -> None:
        urls.append(url)
        target.write(source.read_bytes())

    monkeypatch.setattr(qemu_disks, "download", fake_download)

    image = r._resolve_build_base_image("ubuntu:24.04")

    assert image == _cached(tmp_path)
    assert urls == [
        (
            "https://cloud-images.ubuntu.com/releases/server/24.04/release/"
            "ubuntu-24.04-server-cloudimg-amd64.img"
        )
    ]
    assert stat.S_IMODE(image.stat().st_mode) == IMAGE_FILE_MODE
    assert sorted(path.name for path in image.parent.iterdir()) == [image.name]


@pytest.mark.parametrize("failure", ["network", "not qcow2"])
def test_a_failed_download_leaves_no_partial_image(tmp_path, monkeypatch, failure):
    def fake_download(url: str, target: BinaryIO, *, timeout: float) -> None:
        if failure == "network":
            raise OSError("connection reset")
        target.write(b"<html>not an image</html>")

    monkeypatch.setattr(qemu_disks, "download", fake_download)

    with pytest.raises(RuntimeError, match="Failed to download Ubuntu cloud image"):
        make_runtime(tmp_path)._resolve_build_base_image("ubuntu:24.04")
    assert list((tmp_path / "images").iterdir()) == []


@pytest.mark.usefixtures("permissive_umask")
async def test_a_seed_iso_holds_the_guest_files_and_leaves_no_work_dir(tmp_path):
    r = make_runtime(tmp_path)
    r._get_ssh_public_key = MagicMock(return_value="ssh-ed25519 KEY runner")

    iso = await r._create_cloud_init_iso("ws1", "10.100.0.2", "10.100.0.1")

    listing = run_host_program(
        [host_program("isoinfo"), "-R", "-f", "-i", str(iso)], timeout=30
    ).stdout.split()
    assert sorted(listing) == ["/meta-data", "/network-config", "/user-data"]
    assert stat.S_IMODE(iso.stat().st_mode) == FILE_MODE
    assert not (r._disk_dir / "ws1-cloud-init").exists()


def test_seed_isos_fall_back_to_mkisofs_and_ignore_the_working_directory(
    tmp_path, monkeypatch
):
    tools = tmp_path / "bin"
    monkeypatch.setenv("PATH", os.pathsep.join(["", host_tools(tools, "mkisofs")]))
    monkeypatch.chdir(host_tools(tmp_path / "work", "genisoimage"))

    assert qemu_disks._iso_tool() == str(tools / "mkisofs")


async def test_seed_isos_need_an_iso_tool(tmp_path, monkeypatch):
    r = make_runtime(tmp_path)
    r._get_ssh_public_key = MagicMock(return_value="ssh-ed25519 KEY runner")
    monkeypatch.setenv("PATH", host_tools(tmp_path / "bin"))

    with pytest.raises(RuntimeError, match="Neither genisoimage nor mkisofs found"):
        await r._create_cloud_init_iso("ws1")

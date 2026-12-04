"""Reviewed bundle, strict archive layout and actual guest installation."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import tarfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.runtime.artifacts import computer_use_artifact as package
from src.runtime.artifacts.manager import RuntimeArtifactManager
from src.runtime.artifacts.spec import ArtifactProvisionError, ArtifactRequestError


@pytest.mark.parametrize(
    ("code", "status", "expected"),
    [
        (0, "install ok installed\ninstall ok installed\n", True),
        (1, "install ok installed\n", False),
        (0, "deinstall ok config-files\ninstall ok installed\n", False),
    ],
)
def test_bridge_dependencies_require_both_installed_packages(code, status, expected):
    with (
        patch.object(package.shutil, "which", return_value="/usr/bin/gdbus"),
        patch.object(package.subprocess, "run") as query,
    ):
        query.return_value = SimpleNamespace(returncode=code, stdout=status)
        assert package.desktop_bridges_available() is expected


def test_bridge_dependencies_require_dbus_helper():
    with patch.object(package.shutil, "which", return_value=None):
        assert package.desktop_bridges_available() is False


def test_shipped_bundle_hash_and_layout():
    spec = json.loads(package.ASSET.with_suffix("").with_suffix(".json").read_text())
    assert package.ASSET.stat().st_size == spec["size"]
    assert package.sha_file(package.ASSET) == spec["sha256"]
    hashes = package.inspect_bundle(package.ASSET)
    with tarfile.open(package.ASSET, "r:gz") as archive:
        manifest = json.load(archive.extractfile("manifest.json"))
    assert manifest["version"] == package.VERSION
    assert {k: v for k, v in hashes.items() if k != "manifest.json"} == manifest[
        "files"
    ]


async def test_windows_guests_are_refused_before_any_download(tmp_path):
    runtime = SimpleNamespace(
        exec_command_wait=AsyncMock(return_value=(0, "win32-x64\n")),
        put_archive=AsyncMock(),
    )
    info = SimpleNamespace(instance_id="windows-guest")
    manager = RuntimeArtifactManager(
        lambda _: info, lambda _: runtime, tmp_path / "state"
    )
    manager._download = AsyncMock()

    with pytest.raises(
        ArtifactRequestError, match=r"^Computer Use requires a Linux workspace$"
    ):
        await manager.ensure_runtime_artifact(
            uuid.uuid4(), "computer-use", package.VERSION
        )

    runtime.exec_command_wait.assert_awaited_once()  # Only the platform probe.
    assert "uname -s" in runtime.exec_command_wait.await_args.args[1][2]
    manager._download.assert_not_awaited()
    runtime.put_archive.assert_not_awaited()
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize(
    ("name", "kind"),
    [("../server.js", tarfile.REGTYPE), ("server.js", tarfile.SYMTYPE)],
)
def test_rejects_archive_traversal_or_links(tmp_path, name, kind):
    path = tmp_path / "bad.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo(name)
        info.type = kind
        info.size = 1
        archive.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(ValueError, match="Invalid"):
        package.inspect_bundle(path)


@pytest.mark.skipif(
    not os.environ.get("CUA_TEST_NODE_ARCHIVE"),
    reason="set CUA_TEST_NODE_ARCHIVE to the pinned official Node archive",
)
async def test_real_manager_guest_install_cache_and_tampering(tmp_path):
    """Use real subprocesses and package bytes through the shared manager."""

    class Guest:
        uploads = 0

        async def exec_command_wait(self, instance, command, *, max_output: int):
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await process.communicate()
            return process.returncode, stdout.decode()

        async def put_archive(self, instance, directory, payload):
            self.uploads += 1
            with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
                for member in archive:
                    assert "/" not in member.name
                    assert member.isfile()
                    await asyncio.to_thread(
                        Path(directory, member.name).write_bytes,
                        archive.extractfile(member).read(),
                    )

    guest = Guest()
    manager = RuntimeArtifactManager(
        lambda _: SimpleNamespace(instance_id="guest"),
        lambda _: guest,
        tmp_path / "cache",
        guest_runtime_root=str(tmp_path / "runtimes"),
    )

    async def download(url, size, digest, destination):
        source = Path(os.environ["CUA_TEST_NODE_ARCHIVE"])
        assert (await asyncio.to_thread(source.stat)).st_size == size
        assert package.sha_file(source) == digest
        shutil.copyfile(source, destination)

    manager._download = download
    workspace = uuid.uuid4()
    result = await manager.ensure_runtime_artifact(
        workspace, "computer-use", package.VERSION
    )
    assert await asyncio.to_thread(Path(result["path"]).is_file)
    assert (
        await manager.ensure_runtime_artifact(
            workspace, "computer-use", package.VERSION
        )
        == result
    )
    assert guest.uploads == 1
    server = Path(result["path"]).with_name("server.js")
    server.chmod(0o644)
    server.write_text("changed")
    with pytest.raises(ArtifactProvisionError):
        await manager.ensure_runtime_artifact(
            workspace, "computer-use", package.VERSION
        )
    # pytest can remove immutable installed trees after the verification test.
    for path in tmp_path.rglob("*"):
        if path.is_dir():
            path.chmod(0o755)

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
from unittest.mock import AsyncMock, Mock, patch

import pytest
import structlog
from typing_extensions import override

from src.runtime.artifacts import computer_use_artifact as package
from src.runtime.artifacts import manager as artifact_manager
from src.runtime.artifacts.manager import RuntimeArtifactManager
from src.runtime.artifacts.spec import ArtifactRequestError
from src.runtime.base import GuestCommand
from tests.support.runtime import FakeRuntime, running, runtime_of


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
        manifest_file = archive.extractfile("manifest.json")
        assert manifest_file is not None
        manifest = json.load(manifest_file)
    assert manifest["version"] == package.VERSION
    assert {k: v for k, v in hashes.items() if k != "manifest.json"} == manifest[
        "files"
    ]


class _PlatformGuest(FakeRuntime):
    """A guest that answers every command with its platform name."""

    def __init__(self, platform: str) -> None:
        self.platform = platform
        self.commands: list[list[str]] = []
        self.archives: list[str] = []

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        self.commands.append(command.argv)
        return 0, self.platform + "\n"

    @override
    async def _extract_archive(self, instance_id: str, path: str, data: bytes) -> None:
        self.archives.append(path)


async def test_windows_guests_are_refused_before_any_download(tmp_path):
    runtime = _PlatformGuest("win32-x64")
    manager = RuntimeArtifactManager(
        running("windows-guest"), runtime_of(runtime), tmp_path / "state"
    )
    download = AsyncMock()
    manager._download = download

    with pytest.raises(
        ArtifactRequestError, match=r"^Computer Use requires a Linux workspace$"
    ):
        await manager.ensure_runtime_artifact(
            uuid.uuid4(), "computer-use", package.VERSION
        )

    (probe,) = runtime.commands  # Only the platform probe.
    assert "uname -s" in probe[2]
    download.assert_not_awaited()
    assert runtime.archives == []
    assert not (tmp_path / "state").exists()


async def test_an_intact_runtime_costs_one_guest_check_and_no_host_work(
    tmp_path, monkeypatch
):
    """The pinned Node archive is unpacked once per runner, not per start."""

    class Guest(_PlatformGuest):
        @override
        async def _run_command(
            self, instance_id: str, command: GuestCommand
        ) -> tuple[int, str]:
            probe = await super()._run_command(instance_id, command)
            return probe if "uname -s" in command.argv[2] else (0, package.VERSION)

    runtime = Guest("linux-x64")
    manager = RuntimeArtifactManager(
        running("guest"), runtime_of(runtime), tmp_path / "state"
    )
    cached_node = AsyncMock(return_value=tmp_path / "node.tar.xz")
    node_hash = Mock(return_value="a" * 64)
    monkeypatch.setattr(manager, "_cached_node", cached_node)
    monkeypatch.setattr(artifact_manager, "_node_hash", node_hash)

    for _ in range(3):
        result = await manager.ensure_runtime_artifact(
            uuid.uuid4(), "computer-use", package.VERSION
        )
        assert result["ok"] is True

    cached_node.assert_awaited_once()
    node_hash.assert_called_once()
    assert runtime.archives == []
    actions = [c[3] for c in runtime.commands if "uname -s" not in c[2]]
    assert actions == ["verify"] * 3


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

    class Guest(FakeRuntime):
        uploads = 0

        @override
        async def _run_command(
            self, instance_id: str, command: GuestCommand
        ) -> tuple[int, str]:
            assert command.workdir is None
            assert command.env is None
            process = await asyncio.create_subprocess_exec(
                *command.argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await process.communicate()
            assert process.returncode is not None
            return process.returncode, stdout.decode()

        @override
        async def _extract_archive(
            self, instance_id: str, path: str, data: bytes
        ) -> None:
            self.uploads += 1
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                for member in archive:
                    assert "/" not in member.name
                    assert member.isfile()
                    content = archive.extractfile(member)
                    assert content is not None
                    await asyncio.to_thread(
                        Path(path, member.name).write_bytes, content.read()
                    )

    guest = Guest()
    manager = RuntimeArtifactManager(
        running("guest"),
        runtime_of(guest),
        tmp_path / "cache",
        guest_runtime_root=str(tmp_path / "runtimes"),
    )

    async def download(
        url: str, expected_size: int, expected_digest: str, destination: Path
    ) -> None:
        source = Path(os.environ["CUA_TEST_NODE_ARCHIVE"])
        assert (await asyncio.to_thread(source.stat)).st_size == expected_size
        assert package.sha_file(source) == expected_digest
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
    pinned = package.sha_file(server)
    server.chmod(0o644)
    server.write_text("changed")
    with structlog.testing.capture_logs() as logs:
        assert (
            await manager.ensure_runtime_artifact(
                workspace, "computer-use", package.VERSION
            )
            == result
        )
    # The tampered runtime was set aside, replaced once and deleted.
    assert (package.sha_file(server), server.stat().st_mode & 0o777) == (pinned, 0o444)
    assert not list(server.parent.parent.glob(package.SET_ASIDE_PREFIX + "*"))
    warnings = [entry for entry in logs if entry["log_level"] == "warning"]
    assert [(entry["event"], entry["reason"]) for entry in warnings] == [
        ("runtime_artifact_replaced", "wrong_mode")
    ]
    assert guest.uploads == 2
    # pytest can remove immutable installed trees after the verification test.
    for path in tmp_path.rglob("*"):
        if path.is_dir():
            path.chmod(0o755)

"""Claude release fakes, fixture manifests and guest scripts shared by the tests."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

from typing_extensions import override

from src.models import WorkspaceInfo
from src.runtime.artifacts import manager as artifact_manager
from src.runtime.artifacts import spec as artifacts
from src.runtime.artifacts import transfer as artifact_transfer
from src.runtime.artifacts.manager import RuntimeArtifactManager
from src.runtime.base import GuestCommand
from tests.support.local_runtime import run_guest_command_sync
from tests.support.runtime import FakeRuntime, runtime_of


class FakeArtifactRuntime(FakeRuntime):
    """Runtime fake for fast unit coverage; guest commands are canned."""

    def __init__(self, platform: str = "linux-x64") -> None:
        self.platform = platform
        #: Awaited with ``(instance_id, argv)`` for every guest command.
        self.commands = AsyncMock(side_effect=self._exec)
        #: Awaited with ``(instance_id, path, data)`` for every upload.
        self.archives = AsyncMock()
        self.install_rc = 0
        #: Whether the guest holds the runtime (an installer sets it).
        self.installed = False
        self.output = "2.1.354\n"
        self.platform_probe_failure = False

    async def _exec(self, instance_id: str, command: list[str]) -> tuple[int, str]:
        if command[0] == "sh" and command[1] == "-c":
            if "uname" in command[2]:
                if self.platform_probe_failure:
                    return (0, "")
                return (0, self.platform + "\n")
            if command[3] == "opencuria-artifact-installer":
                self.installed = self.install_rc == 0
            elif command[3] == "opencuria-artifact-verify" and not self.installed:
                return (4, "")
            return (self.install_rc, self.output)
        raise AssertionError(command)

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        assert command.workdir is None
        return await self.commands(instance_id, command.argv)

    @override
    async def _extract_archive(self, instance_id: str, path: str, data: bytes) -> None:
        await self.archives(instance_id, path, data)


def fixture_manifest(tmp_path, payload: bytes, monkeypatch):
    """Pin *payload* as the linux-x64 Claude release of a consistent manifest."""
    digest = hashlib.sha256(payload).hexdigest()
    pins = {**artifacts.CLAUDE_PLATFORM_PINS, "linux-x64": (digest, len(payload))}
    for module in (artifacts, artifact_transfer, artifact_manager):
        monkeypatch.setattr(module, "CLAUDE_PLATFORM_PINS", pins)
    manifest = json.loads(artifacts.ARTIFACT_MANIFEST_PATH.read_text("utf-8"))
    manifest["artifacts"]["claude-agent"]["platforms"]["linux-x64"].update(
        sha256=digest,
        size=len(payload),
    )
    entry = manifest["artifacts"]["claude-agent"]
    entry["manifest_sha256"] = "x"
    canonical = (json.dumps(manifest, indent=2) + "\n").encode()
    spec_digest = hashlib.sha256(canonical).hexdigest()
    for module in (artifacts, artifact_transfer):
        monkeypatch.setattr(module, "CLAUDE_ARTIFACT_SPEC_SHA256", spec_digest)
    entry["manifest_sha256"] = spec_digest
    manifest_path = tmp_path / "artifact_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest_path, digest


def make_claude_setup(tmp_path, monkeypatch):
    """A manager whose canned guest installs a small pinned fixture payload."""
    payload = b"small verified fixture binary"
    manifest_path, digest = fixture_manifest(tmp_path, payload, monkeypatch)
    runtime = FakeArtifactRuntime()
    info = WorkspaceInfo(uuid.uuid4(), "container-1", "running")
    manager = RuntimeArtifactManager(
        lambda _: info,
        runtime_of(runtime),
        tmp_path / "runner-state",
        manifest_path=manifest_path,
        guest_runtime_root=str(tmp_path / "guest" / "runtimes"),
    )

    async def write_download(url, size, expected_digest, destination):
        assert url.endswith("/linux-x64/claude")
        assert size == len(payload)
        assert expected_digest == digest
        destination.write_bytes(payload)

    manager._download = AsyncMock(side_effect=write_download)
    return manager, runtime, info, payload, digest


def fake_claude_bytes(log: Path, version: str = "2.1.354") -> bytes:
    """A tiny executable that answers --version like the release and logs $0."""
    return (
        "#!/bin/sh\n"
        f'printf "%s\\n" "$0" >> "{log}"\n'
        f"printf '{version} (Claude Code)\\n'\n"
    ).encode()


def fake_claude_release(tmp_path, version: str = "2.1.354") -> tuple[Path, str, Path]:
    """Upload a fake release; return its guest path, digest and invocation log."""
    log = tmp_path / "invocations.log"
    source = tmp_path / "upload" / "opencuria-claude-agent-fixture"
    source.parent.mkdir(exist_ok=True)
    source.write_bytes(fake_claude_bytes(log, version))
    return source, hashlib.sha256(source.read_bytes()).hexdigest(), log


def guest_script(script: str, *args: str) -> tuple[int, str]:
    """Run a guest shell script locally; return its exit status and stdout."""
    result = run_guest_command_sync(["sh", "-c", script, "opencuria-test", *args])
    return result.returncode, result.stdout

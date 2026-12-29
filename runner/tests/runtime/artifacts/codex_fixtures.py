"""Package builders, pins and fakes shared by the Codex artifact tests."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import io
import json
import shutil
import tarfile
import uuid
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock

from typing_extensions import override

from src.models import WorkspaceInfo
from src.runtime.artifacts import codex_artifact as codex
from src.runtime.artifacts import spec as artifacts
from src.runtime.artifacts import transfer as artifact_transfer
from src.runtime.artifacts.manager import RuntimeArtifactManager
from src.runtime.base import GuestCommand
from src.runtime.guest_paths import GUEST_TMP
from tests.support.runtime import FakeRuntime, runtime_of

TARGET = "x86_64-unknown-linux-musl"


WINDOWS_TARGET = "x86_64-pc-windows-msvc"


# Independent oracle of the official package layouts (inspected release assets).
LINUX_FILES = {
    "bin/codex-app-server",
    "bin/codex-code-mode-host",
    "bin/codex-exec-server",
    "codex-package.json",
    "codex-path/rg",
    "codex-resources/bwrap",
}


def expected_metadata(target):
    suffix = ".exe" if target == WINDOWS_TARGET else ""
    return {
        "layoutVersion": 1,
        "version": codex.VERSION,
        "target": target,
        "variant": "codex-app-server",
        "entrypoint": "bin/codex-app-server" + suffix,
        "execServer": "bin/codex-exec-server" + suffix,
        "resourcesDir": "codex-resources",
        "pathDir": "codex-path",
    }


def package_bytes(
    *, target=TARGET, extra=None, omit=None, layout=None, version="0.179.0"
):
    metadata = expected_metadata(target)
    files = dict.fromkeys(
        codex.TARGETS[layout or target].files,
        f"#!/bin/sh\nprintf 'codex-app-server {version}\\n'\n".encode(),
    )
    files["codex-package.json"] = json.dumps(metadata).encode()
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name in sorted(codex.DIRECTORIES):
            member = tarfile.TarInfo(name)
            member.type = tarfile.DIRTYPE
            archive.addfile(member)
        for name, data in sorted(files.items()):
            if name == omit:
                continue
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        if extra is not None:
            archive.addfile(extra, io.BytesIO(b"x" * min(extra.size, 100)))
    return output.getvalue()


class LocalPackageRuntime(FakeRuntime):
    """Execute the real guest installer and transport wrapper using local files."""

    def __init__(self, platform: str = "linux-x64") -> None:
        self.platform = platform
        self.uploads: list[Path] = []
        self.commands: list[list[str]] = []
        self.upload_gate: asyncio.Event | None = None
        self.upload_entered = asyncio.Event()
        self.cleaned = asyncio.Event()
        #: Called with each finished command's argv (tests change the guest).
        self.after_command: Callable[[list[str]], None] | None = None

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        argv = command.argv
        assert command.workdir is None
        assert command.env is None
        self.commands.append(argv)
        if "uname -s" in argv[2]:
            return 0, self.platform + "\n"
        if argv[:2] == ["sh", "-c"]:
            self.cleaned.set()
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        output, _error = await proc.communicate()
        assert proc.returncode is not None
        if self.after_command is not None:
            self.after_command(argv)
        return proc.returncode, output.decode()

    @override
    async def _extract_archive(self, instance_id: str, path: str, data: bytes) -> None:
        assert path == GUEST_TMP
        self.upload_entered.set()
        if self.upload_gate:
            await self.upload_gate.wait()
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            members = archive.getmembers()
            assert len(members) == 1
            assert members[0].isfile()
            assert "/" not in members[0].name
            source = Path(path) / members[0].name
            self.uploads.append(source)
            member = archive.extractfile(members[0])
            assert member is not None
            with source.open("xb") as output:
                shutil.copyfileobj(member, output)


def set_aside(installed: Path) -> list[Path]:
    """Return the invalid installations renamed aside next to *installed*."""
    return sorted(installed.parent.glob(codex.SET_ASIDE_PREFIX + "*"))


def make_codex_setup(tmp_path, monkeypatch, platform="linux-x64", version="0.179.0"):
    """A manager whose local guest installs a fixture package of *version*."""
    target = codex.target_for_platform(platform)
    payload = package_bytes(target=target, version=version)
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setitem(
        codex.TARGETS,
        target,
        dataclasses.replace(codex.TARGETS[target], sha256=digest, size=len(payload)),
    )
    manifest = json.loads(artifacts.ARTIFACT_MANIFEST_PATH.read_text())
    manifest["artifacts"]["codex-agent"] = codex.manifest_entry()
    manifest["artifacts"]["claude-agent"]["manifest_sha256"] = "x"
    canonical_hash = hashlib.sha256(
        (json.dumps(manifest, indent=2) + "\n").encode()
    ).hexdigest()
    for module in (artifacts, artifact_transfer):
        monkeypatch.setattr(module, "CLAUDE_ARTIFACT_SPEC_SHA256", canonical_hash)
    manifest["artifacts"]["claude-agent"]["manifest_sha256"] = canonical_hash
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest))
    runtime = LocalPackageRuntime(platform)
    info = WorkspaceInfo(uuid.uuid4(), "local-guest", "running")
    manager = RuntimeArtifactManager(
        lambda _: info,
        runtime_of(runtime),
        tmp_path / "state",
        manifest_path=manifest_path,
        guest_runtime_root=str(tmp_path / "guest" / "runtimes"),
    )

    async def download(url, size, sha, destination):
        assert url == codex.manifest_entry()["platforms"][platform]["url"]
        assert (sha, size) == (digest, len(payload))
        destination.write_bytes(payload)

    manager._download = AsyncMock(side_effect=download)
    return manager, runtime, info

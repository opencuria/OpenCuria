"""Package builders, pins and fakes shared by the Codex artifact tests."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import io
import json
import shutil
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from src.runtime.artifacts import codex_artifact as codex
from src.runtime.artifacts import spec as artifacts
from src.runtime.artifacts import transfer as artifact_transfer
from src.runtime.artifacts.manager import RuntimeArtifactManager
from src.runtime.guest_paths import GUEST_TMP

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


def package_bytes(*, target=TARGET, extra=None, omit=None, layout=None):
    metadata = expected_metadata(target)
    files = dict.fromkeys(
        codex.TARGETS[layout or target].files,
        b"#!/bin/sh\nprintf 'codex-app-server 0.166.0\\n'\n",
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


class LocalPackageRuntime:
    """Execute the real guest installer and transport wrapper using local files."""

    def __init__(self, platform="linux-x64"):
        self.platform = platform
        self.uploads = []
        self.commands = []
        self.upload_gate = None
        self.upload_entered = asyncio.Event()
        self.cleaned = asyncio.Event()

    async def exec_command_wait(self, instance, command, *, max_output: int):
        self.commands.append(command)
        if "uname -s" in command[2]:
            return 0, self.platform + "\n"
        if command[:2] == ["sh", "-c"]:
            self.cleaned.set()
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        output, _error = await proc.communicate()
        return proc.returncode, output.decode()

    async def put_archive(self, instance, path, data):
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
            with source.open("xb") as output:
                shutil.copyfileobj(archive.extractfile(members[0]), output)


def make_codex_setup(tmp_path, monkeypatch, platform="linux-x64"):
    target = codex.target_for_platform(platform)
    payload = package_bytes(target=target)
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
    info = SimpleNamespace(instance_id="local-guest")
    manager = RuntimeArtifactManager(
        lambda _: info,
        lambda _: runtime,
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

"""Pinned runtime artifact provisioning and a real local guest integration."""

from __future__ import annotations

import asyncio
import functools
import io
import os
import shutil
import tarfile
import tempfile
import unittest
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from src.config import RunnerSettings
from src.runtime.artifacts import spec as artifacts
from src.runtime.artifacts.manager import RuntimeArtifactManager
from src.runtime.artifacts.spec import ArtifactProvisionError
from src.runtime.guest_paths import guest_temp_path
from tests.runtime.artifacts.claude_fixtures import (
    FakeArtifactRuntime,
    fake_claude_release,
    guest_script,
)
from tests.support.interface import make_interface
from tests.support.local_runtime import run_guest_command_sync
from tests.support.runtime import running, runtime_of


@pytest.mark.asyncio
async def test_ensure_downloads_once_caches_hash_and_returns_pinned_path(setup_manager):
    manager, runtime, _info, _payload, digest = setup_manager
    workspace_id = uuid.uuid4()

    first = await manager.ensure_runtime_artifact(
        workspace_id, "claude-agent", "2.1.354"
    )
    second = await manager.ensure_runtime_artifact(
        workspace_id, "claude-agent", "2.1.354"
    )

    assert first == {
        "ok": True,
        "path": f"{manager._guest_runtime_root}/claude-agent/2.1.354/claude",
        "version": "2.1.354",
        "platform": "linux-x64",
    }
    assert second == first
    manager._download.assert_awaited_once()
    # An intact installation is only verified, never uploaded again.
    runtime.archives.assert_awaited_once()
    archive = runtime.archives.await_args.args[2]
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        assert len(tar.getnames()) == 1
        assert tar.getnames()[0].startswith(f"opencuria-claude-agent-{digest}-")


@pytest.mark.asyncio
async def test_cache_hash_mismatch_triggers_a_verified_redownload(setup_manager):
    manager, runtime, _info, _payload, digest = setup_manager
    await manager.ensure_runtime_artifact(uuid.uuid4(), "claude-agent", "2.1.354")
    cache = next((manager._state_dir / "artifacts").rglob("claude"))
    cache.write_bytes(b"corrupt")
    runtime.installed = False  # Another guest without the runtime.

    await manager.ensure_runtime_artifact(uuid.uuid4(), "claude-agent", "2.1.354")

    assert manager._download.await_count == 2
    assert manager._hash_file(cache) == digest


@pytest.mark.asyncio
async def test_a_check_that_takes_too_long_uploads_nothing(setup_manager, monkeypatch):
    """A busy guest is slow to read an intact runtime; an upload would slow it more."""
    manager, runtime, _info, _payload, _digest = setup_manager
    runtime.installed = True
    limits: list[float] = []

    async def too_slow(target, command, timeout):
        limits.append(timeout)
        raise asyncio.TimeoutError

    monkeypatch.setattr(manager, "_guest_command", too_slow)

    with pytest.raises(ArtifactProvisionError, match="provisioning failed"):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "claude-agent", "2.1.354")

    assert limits == [180]
    runtime.archives.assert_not_awaited()


@pytest.mark.asyncio
async def test_checking_a_runtime_may_take_as_long_as_installing_it(
    setup_manager, monkeypatch
):
    """An antivirus scan can delay the first launch, whichever command it is in."""
    manager, _runtime, _info, _payload, _digest = setup_manager
    limits: list[float] = []

    def noting(name: str) -> None:
        original = getattr(manager, name)

        async def noted(target, command, timeout):
            limits.append(timeout)
            return await original(target, command, timeout)

        monkeypatch.setattr(manager, name, noted)

    noting("_guest_command")
    noting("_settled_guest_command")

    await manager.ensure_runtime_artifact(uuid.uuid4(), "claude-agent", "2.1.354")

    # Not there, installed, checked again.
    assert limits == [180, 180, 180]


@pytest.mark.asyncio
async def test_a_guest_that_never_answers_keeps_no_other_one_from_its_agent(
    setup_manager, monkeypatch
):
    """All workspaces share the runner's cache, whichever guest is slow to check."""
    manager, _runtime, _info, _payload, _digest = setup_manager
    slow, other = uuid.uuid4(), uuid.uuid4()
    reached = asyncio.Event()
    check = manager._guest_command

    async def check_unless_slow(target, command, timeout):
        if target.workspace_id == slow:
            reached.set()
            await asyncio.Event().wait()
        return await check(target, command, timeout)

    monkeypatch.setattr(manager, "_guest_command", check_unless_slow)
    stuck = asyncio.create_task(
        manager.ensure_runtime_artifact(slow, "claude-agent", "2.1.354")
    )
    try:
        await asyncio.wait_for(reached.wait(), 5)
        result = await asyncio.wait_for(
            manager.ensure_runtime_artifact(other, "claude-agent", "2.1.354"), 5
        )
        assert result["ok"]
        assert not stuck.done()
    finally:
        stuck.cancel()
        await asyncio.gather(stuck, return_exceptions=True)


@pytest.mark.asyncio
async def test_an_intact_runtime_of_a_replaced_workspace_is_refused(setup_manager):
    manager, runtime, info, _payload, _digest = setup_manager
    runtime.installed = True

    async def replaced_meanwhile(instance: str, command: list[str]) -> tuple[int, str]:
        result = await runtime._exec(instance, command)
        if "opencuria-artifact-verify" in command:
            info.instance_id = "container-2"
        return result

    runtime.commands.side_effect = replaced_meanwhile

    with pytest.raises(ArtifactProvisionError, match="Workspace changed"):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "claude-agent", "2.1.354")

    runtime.archives.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejects_unsupported_guest_platform_and_unapproved_artifact(
    setup_manager,
):
    manager, runtime, _info, _payload, _digest = setup_manager
    runtime.platform = "linux-riscv64"
    with pytest.raises(ValueError, match="Unsupported workspace platform"):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "claude-agent", "2.1.354")
    with pytest.raises(ValueError, match="Unapproved"):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "anything", "2.1.354")
    manager._download.assert_not_awaited()


def _run_platform_probe(tmp_path, system, machine):
    """Run the real guest probe with a fake ``uname`` first on PATH."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    uname = fake_bin / "uname"
    uname.write_text(
        "#!/bin/sh\n"
        f'case "$1" in -s) printf "%s\\n" "{system}" ;; '
        f'-m) printf "%s\\n" "{machine}" ;; *) exit 9 ;; esac\n'
    )
    uname.chmod(0o755)
    result = run_guest_command_sync(
        ["sh", "-c", artifacts.GUEST_PLATFORM_PROBE],
        env={"PATH": f"{fake_bin}:/usr/bin:/bin"},
    )
    return result.returncode, result.stdout


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("MSYS_NT-10.0-26100", "x86_64", "win32-x64\n"),
        ("CYGWIN_NT-10.0-26100", "x86_64", "win32-x64\n"),
        ("MSYS_NT-10.0-26100", "aarch64", None),
        ("MINGW64_NT-10.0-26100", "x86_64", None),
        ("Darwin", "arm64", None),
        ("Linux", "riscv64", None),
    ],
)
def test_guest_platform_probe_reports_windows_msys_guests(
    tmp_path, system, machine, expected
):
    code, output = _run_platform_probe(tmp_path, system, machine)
    if expected is None:
        assert code != 0
        assert output == ""
    else:
        assert (code, output) == (0, expected)
        assert RuntimeArtifactManager._platform_key(output) == "win32-x64"


@pytest.mark.parametrize(
    ("machine", "arch"), [("x86_64", "x64"), ("amd64", "x64"), ("aarch64", "arm64")]
)
def test_guest_platform_probe_linux_output_is_unchanged(tmp_path, machine, arch):
    code, output = _run_platform_probe(tmp_path, "Linux", machine)
    assert code == 0
    assert output in {f"linux-{arch}\n", f"linux-{arch}-musl\n"}


@pytest.mark.asyncio
async def test_rejects_stale_claude_version_before_provisioning(setup_manager):
    manager, runtime, _info, _payload, _digest = setup_manager

    with pytest.raises(ValueError, match="Unapproved runtime artifact or version"):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "claude-agent", "2.1.316")

    runtime.commands.assert_not_awaited()
    manager._download.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", tuple(artifacts.CLAUDE_PLATFORM_PINS))
async def test_all_pinned_sizes_fit_and_are_accepted_by_provisioning(
    tmp_path, platform, monkeypatch
):
    """Provision each official platform pin through a pre-populated local cache."""
    digest, size = artifacts.CLAUDE_PLATFORM_PINS[platform]
    assert size <= artifacts.ARTIFACT_MAX_DOWNLOAD_SIZE

    runtime = FakeArtifactRuntime(platform=platform)
    manager = RuntimeArtifactManager(
        running("container-1"),
        runtime_of(runtime),
        tmp_path / "runner-state",
        guest_runtime_root=str(tmp_path / "guest" / "runtimes"),
    )
    cache = manager._safe_cache_dirs(platform, digest) / "claude"
    with cache.open("wb") as cached_binary:
        cached_binary.truncate(size)
    monkeypatch.setattr(manager, "_hash_file", lambda _path: digest)
    put_files = AsyncMock()
    monkeypatch.setattr(manager, "_put_files", put_files)
    download = AsyncMock(side_effect=AssertionError("unexpected download"))
    manager._download = download

    result = await manager.ensure_runtime_artifact(
        uuid.uuid4(), "claude-agent", "2.1.354"
    )

    assert result["ok"] is True
    assert result["platform"] == platform
    assert result["version"] == "2.1.354"
    binary = "claude.exe" if platform == "win32-x64" else "claude"
    assert result["path"] == (
        f"{manager._guest_runtime_root}/claude-agent/2.1.354/{binary}"
    )
    _missing, install, verify = (
        call.args[1] for call in runtime.commands.await_args_list[1:]
    )
    assert install[3] == "opencuria-artifact-installer"
    assert install[-1] == binary
    assert verify[3] == "opencuria-artifact-verify"
    assert verify[-1] == binary
    download.assert_not_awaited()
    put_files.assert_awaited_once()
    assert put_files.await_args is not None
    assert list(put_files.await_args.args[2].values()) == [cache]


@pytest.mark.parametrize("binary", ["claude", "claude.exe"])
def test_guest_installer_stages_and_publishes_the_platform_binary_name(
    tmp_path, binary
):
    source, digest, log = fake_claude_release(tmp_path)
    root = tmp_path / "guest" / "runtimes"
    stage_name = ".claude-stage-" + uuid.uuid4().hex

    code, output = guest_script(
        artifacts.GUEST_INSTALLER,
        str(source),
        digest,
        "2.1.354",
        stage_name,
        str(root),
        binary,
    )

    assert (code, output) == (0, "2.1.354\n")
    version_dir = root / "claude-agent" / "2.1.354"
    assert sorted(p.name for p in version_dir.iterdir()) == [binary]
    final = version_dir / binary
    assert final.stat().st_mode & 0o777 == 0o555
    assert not source.exists()
    suffix = ".exe" if binary == "claude.exe" else ""
    # The stage was executed under its .exe name before the hard-link publish.
    assert log.read_text().splitlines()[0] == str(version_dir / (stage_name + suffix))
    assert guest_script(
        artifacts.GUEST_VERIFY, str(root), digest, "2.1.354", binary
    ) == (0, "2.1.354\n")
    other = "claude" if binary == "claude.exe" else "claude.exe"
    assert (
        guest_script(artifacts.GUEST_VERIFY, str(root), digest, "2.1.354", other)[0]
        == 4
    )


@pytest.mark.parametrize(
    "binary",
    ["", "claude.EXE", "claude.sh", "../claude", "bin/claude", "claude.exe.exe"],
)
def test_guest_scripts_reject_unexpected_binary_names(tmp_path, binary):
    source, digest, log = fake_claude_release(tmp_path)
    root = tmp_path / "guest" / "runtimes"
    stage_name = ".claude-stage-" + uuid.uuid4().hex

    code, output = guest_script(
        artifacts.GUEST_INSTALLER,
        str(source),
        digest,
        "2.1.354",
        stage_name,
        str(root),
        binary,
    )

    assert (code, output) == (2, "")
    assert not root.exists()
    assert not log.exists()
    root.mkdir(parents=True)
    assert guest_script(
        artifacts.GUEST_VERIFY, str(root), digest, "2.1.354", binary
    ) == (4, "")


@pytest.mark.asyncio
async def test_provision_failure_is_sanitized(setup_manager):
    manager, runtime, _info, _payload, _digest = setup_manager
    runtime.archives.side_effect = RuntimeError("secret stdout or env")

    with pytest.raises(
        ArtifactProvisionError, match="Runtime artifact provisioning failed"
    ) as exc:
        await manager.ensure_runtime_artifact(uuid.uuid4(), "claude-agent", "2.1.354")

    assert "secret" not in str(exc.value)


@pytest.mark.asyncio
async def test_cancelled_archive_upload_is_settled_then_temp_is_removed(setup_manager):
    manager, runtime, _info, _payload, _digest = setup_manager
    runtime.platform_probe_failure = False
    entered = asyncio.Event()
    finish_upload = asyncio.Event()
    cleaned = asyncio.Event()

    async def upload(_instance, _directory, _archive):
        entered.set()
        await finish_upload.wait()

    async def cleanup(_instance: str, command: list[str]) -> tuple[int, str]:
        assert command[0:2] == ["sh", "-c"]
        if "uname -s" in command[2]:
            return 0, "linux-x64\n"
        if command[3] == "opencuria-artifact-verify":
            return 4, ""
        cleaned.set()
        return 0, ""

    runtime.platform = "linux-x64"
    runtime.archives.side_effect = upload

    async def platform_exec(_instance: str, command: list[str]) -> tuple[int, str]:
        if "uname" in command[2]:
            return 0, "linux-x64\n"
        return await cleanup(_instance, command)

    runtime.commands.side_effect = platform_exec
    request = asyncio.create_task(
        manager.ensure_runtime_artifact(uuid.uuid4(), "claude-agent", "2.1.354")
    )
    await asyncio.wait_for(entered.wait(), 2)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert not cleaned.is_set()
    finish_upload.set()
    for _ in range(100):
        if cleaned.is_set():
            break
        await asyncio.sleep(0.01)
    assert cleaned.is_set()
    assert not manager._background_guest_tasks


_CLAUDE_RELEASE_URL = (
    "https://downloads.claude.ai/claude-code-releases/2.1.354/linux-x64/claude"
)


class _ReleaseContent:
    def __init__(self, source: Path) -> None:
        self._source = source

    async def iter_chunked(self, chunk_size: int) -> AsyncIterator[bytes]:
        stream = await asyncio.to_thread(self._source.open, "rb")
        try:
            while chunk := await asyncio.to_thread(stream.read, chunk_size):
                yield chunk
        finally:
            await asyncio.to_thread(stream.close)


class _ReleaseResponse:
    def __init__(self, source: Path, size: int) -> None:
        self.status = 200
        self.headers = {"Content-Length": str(size)}
        self.content = _ReleaseContent(source)

    async def __aenter__(self) -> _ReleaseResponse:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _ReleaseSession:
    """``aiohttp.ClientSession`` stand-in serving one local Claude release."""

    def __init__(self, source: Path, size: int, *, timeout: object) -> None:
        self.timeout = timeout
        self._source = source
        self._size = size

    async def __aenter__(self) -> _ReleaseSession:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    def get(self, url: str, *, allow_redirects: bool) -> _ReleaseResponse:
        assert url == _CLAUDE_RELEASE_URL
        assert allow_redirects is False
        return _ReleaseResponse(self._source, self._size)


class _LocalClaudeGuest:
    """Guest transport that runs the real installer scripts below *root*."""

    GUEST_ROOT = "/opt/opencuria/runtimes"

    def __init__(self, root: Path, expected: str) -> None:
        self.root = root
        self.expected = expected
        self.uploaded_names: list[str] = []

    def _extract(self, archive: bytes) -> None:
        with tarfile.open(fileobj=io.BytesIO(archive)) as archive_file:
            members = archive_file.getmembers()
            assert len(members) == 1
            member = members[0]
            assert member.name.startswith(f"opencuria-claude-agent-{self.expected}-")
            self.uploaded_names.append(member.name)
            destination = self.root / "tmp" / member.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            source = archive_file.extractfile(member)
            assert source is not None
            with source as contents, destination.open("wb") as output:
                shutil.copyfileobj(contents, output, length=1024 * 1024)
            destination.chmod(0o600)

    async def put_archive(
        self, _instance: str, _directory: str, archive: bytes
    ) -> None:
        await asyncio.to_thread(self._extract, archive)

    def _local(self, value: str, archive_source: str, local_source: str) -> str:
        """Map guest paths of the uploaded binary and runtimes below *root*."""
        local_root = str(self.root / "opt/opencuria/runtimes")
        return value.replace(archive_source, local_source).replace(
            self.GUEST_ROOT, local_root
        )

    async def exec(self, _instance: str, command: list[str]) -> tuple[int, str]:
        if "uname -s" in command[2]:
            return 0, "linux-x64\n"
        if command[3] == "opencuria-artifact-verify" and not self.uploaded_names:
            return 4, ""
        archive_source = guest_temp_path(self.uploaded_names[-1])
        local_source = str(self.root / "tmp" / archive_source.rsplit("/", 1)[1])
        script = self._local(command[2], archive_source, local_source)
        args = [
            self._local(arg, archive_source, local_source)
            if arg in (archive_source, self.GUEST_ROOT)
            else arg
            for arg in command[3:]
        ]
        completed = await asyncio.create_subprocess_exec(
            "sh",
            "-c",
            script,
            *args,
            cwd=str(self.root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await completed.communicate()
        output = (stdout + stderr).decode()
        if completed.returncode:
            pytest.fail(f"guest script failed {completed.returncode}: {output[-1000:]}")
        return 0, output


def _assert_pinned_install(
    manager: RuntimeArtifactManager, installed: Path, expected: str, size: int
) -> None:
    """The runner cache and the guest both hold the exact pinned executable."""
    cached_binary = next((manager._state_dir / "artifacts").rglob("claude"))
    assert cached_binary.stat().st_size == size
    assert manager._hash_file(cached_binary) == expected
    assert installed.is_file()
    assert not installed.is_symlink()
    assert installed.stat().st_mode & 0o777 == 0o555
    assert manager._hash_file(installed) == expected


@pytest.mark.skipif(
    not os.environ.get("CLAUDE_TEST_BINARY")
    or not Path(os.environ["CLAUDE_TEST_BINARY"]).is_file(),
    reason="set CLAUDE_TEST_BINARY to the versioned Claude CLI release binary",
)
@pytest.mark.asyncio
async def test_real_pinned_claude_binary_install_cache_and_corruption(
    tmp_path, monkeypatch
):
    """Run actual release bytes and guest installer through local runtime fakes."""
    source = Path(os.environ["CLAUDE_TEST_BINARY"])
    expected, size = artifacts.CLAUDE_PLATFORM_PINS["linux-x64"]
    assert (await asyncio.to_thread(source.stat)).st_size == size
    assert (
        await asyncio.to_thread(RuntimeArtifactManager._hash_file, source) == expected
    )

    root = tmp_path / "guest"
    root.mkdir()
    runtime = FakeArtifactRuntime()
    manager = RuntimeArtifactManager(
        running("local-guest"),
        runtime_of(runtime),
        tmp_path / "runner-state",
        manifest_path=artifacts.ARTIFACT_MANIFEST_PATH,
        guest_runtime_root=_LocalClaudeGuest.GUEST_ROOT,
    )
    monkeypatch.setattr(
        artifacts.aiohttp,
        "ClientSession",
        functools.partial(_ReleaseSession, source, size),
    )
    guest = _LocalClaudeGuest(root, expected)
    runtime.archives.side_effect = guest.put_archive
    runtime.commands.side_effect = guest.exec
    workspace_id = uuid.uuid4()
    result = await manager.ensure_runtime_artifact(
        workspace_id, "claude-agent", "2.1.354"
    )
    installed = root / result["path"].lstrip("/")
    _assert_pinned_install(manager, installed, expected, size)
    version = await asyncio.create_subprocess_exec(
        str(installed), "--version", stdout=asyncio.subprocess.PIPE
    )
    output, _ = await version.communicate()
    assert version.returncode == 0
    assert output.decode().startswith("2.1.354 ")
    inode = installed.stat().st_ino

    # Idempotent ensure keeps the same pinned executable inode.
    assert (
        await manager.ensure_runtime_artifact(workspace_id, "claude-agent", "2.1.354")
        == result
    )
    assert installed.stat().st_ino == inode

    installed.chmod(0o755)
    installed.write_bytes(b"tampered")
    runtime.commands.side_effect = RuntimeError("corrupt guest executable")
    with pytest.raises(ArtifactProvisionError):
        await manager.ensure_runtime_artifact(workspace_id, "claude-agent", "2.1.354")


class DummyService:
    def __init__(self):
        self.runtime_artifacts = SimpleNamespace(
            ensure_runtime_artifact=AsyncMock(
                return_value={
                    "ok": True,
                    "path": "/opt/opencuria/runtimes/claude-agent/2.1.354/claude",
                    "version": "2.1.354",
                    "platform": "linux-x64",
                }
            )
        )


class ArtifactEnsureHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = DummyService()
        self.interface = make_interface(
            self.service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        self.emit = AsyncMock()
        self.interface._sio.emit = self.emit
        self.handler = self.interface._sio.handlers["/"]["workspace:artifact_ensure"]
        self.workspace_id = str(uuid.uuid4())

    async def _ensure(self, request: dict[str, str]) -> dict[str, Any]:
        self.emit.reset_mock()
        await self.handler(request)
        self.emit.assert_awaited_once()
        assert self.emit.await_args is not None
        event, result = self.emit.await_args.args
        assert event == "workspace:artifact_ensure_result"
        return result

    async def test_emits_correlated_result_for_approved_artifact(self):
        request = {
            "workspace_id": self.workspace_id,
            "request_id": "agent-1",
            "artifact_id": "claude-agent",
            "version": "2.1.354",
        }

        result = await self._ensure(request)

        self.service.runtime_artifacts.ensure_runtime_artifact.assert_awaited_once()
        assert result["ok"]
        assert result["workspace_id"] == self.workspace_id
        assert result["request_id"] == "agent-1"

    async def test_failure_reply_does_not_leak_runtime_output(self):
        self.service.runtime_artifacts.ensure_runtime_artifact.side_effect = (
            RuntimeError("PRIVATE GUEST STDERR")
        )

        result = await self._ensure(
            {
                "workspace_id": self.workspace_id,
                "request_id": "agent-failed",
                "artifact_id": "claude-agent",
                "version": "2.1.354",
            }
        )

        assert not result["ok"]
        assert result["error"] == "Runtime artifact provisioning failed"
        assert "PRIVATE" not in str(result)

    async def test_a_request_for_no_workspace_answers_an_error(self):
        result = await self._ensure(
            {
                "workspace_id": "not-a-uuid",
                "request_id": "r3",
                "artifact_id": "claude-agent",
                "version": "2.1.354",
            }
        )

        assert not result["ok"]
        assert "badly formed" in result["error"]
        self.service.runtime_artifacts.ensure_runtime_artifact.assert_not_awaited()

"""Artifact transfers: manifest pins, approved sources, verified downloads, cache, guest staging."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import tarfile
from collections.abc import AsyncIterable
from contextlib import aclosing
from pathlib import Path
from typing import Any

import pytest
import structlog.testing
from typing_extensions import override

from src.runtime.artifacts import codex_artifact as codex
from src.runtime.artifacts import spec as artifacts
from src.runtime.artifacts import transfer as artifact_transfer
from src.runtime.artifacts.manager import RuntimeArtifactManager
from src.runtime.artifacts.spec import ArtifactProvisionError
from src.runtime.artifacts.transfer import _try_lock
from src.runtime.base import GuestCommand
from src.runtime.guest_paths import GUEST_TMP
from tests.runtime.artifacts.codex_fixtures import TARGET, WINDOWS_TARGET
from tests.support.runtime import FakeRuntime, no_runtime, no_workspace, running


class DownloadResponse:
    def __init__(self, status, *, headers=None, payload=b"release"):
        self.status = status
        self.headers = headers or {}
        self.payload = payload
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def iter_chunked(self, _size):
        yield self.payload


class DownloadSession:
    """An aiohttp session double: answers prepared responses, records the URLs."""

    def __init__(self, *responses: DownloadResponse) -> None:
        self.responses = list(responses)
        self.seen: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    def get(self, url, *, allow_redirects):
        assert not allow_redirects
        self.seen.append(url)
        return self.responses.pop(0)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Serve every ``aiohttp.ClientSession`` the transfers open."""
        monkeypatch.setattr(artifacts.aiohttp, "ClientSession", lambda **_: self)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["digest", "size", "oversize", "redirect", "source"]
)
async def test_codex_download_trust_caps_and_atomic_failure(
    setup_codex, tmp_path, monkeypatch, failure
):
    manager, _, _ = setup_codex
    url = codex.manifest_entry()["platforms"]["linux-x64"]["url"]
    destination = tmp_path / "download.tar.gz"
    payload = b"release"
    size = len(payload)
    digest = hashlib.sha256(payload).hexdigest()
    responses = [DownloadResponse(200, payload=payload)]
    if failure == "digest":
        digest = "0" * 64
    elif failure == "size":
        size -= 1
    elif failure == "oversize":
        size = codex.TARGETS[TARGET].max_archive_size + 1
    elif failure == "redirect":
        responses = [
            DownloadResponse(
                302, headers={"Location": "https://attacker.invalid/asset"}
            )
        ]
    elif failure == "source":
        url = (
            "https://github.com/attacker/codex/releases/download/latest/package.tar.gz"
        )

    DownloadSession(*responses).install(monkeypatch)
    with pytest.raises(ArtifactProvisionError):
        await RuntimeArtifactManager._download(manager, url, size, digest, destination)
    assert not destination.exists()
    assert not list(tmp_path.glob(".download-*"))


@pytest.mark.asyncio
async def test_codex_download_official_redirect_and_verified_atomic_publish(
    setup_codex, tmp_path, monkeypatch
):
    manager, _, _ = setup_codex
    url = codex.manifest_entry()["platforms"]["linux-x64"]["url"]
    asset = "https://release-assets.githubusercontent.com/github-production-release-asset/asset?signature=pinned"
    payload = b"verified official asset fixture"
    session = DownloadSession(
        DownloadResponse(302, headers={"Location": asset}),
        DownloadResponse(200, payload=payload),
    )
    session.install(monkeypatch)
    destination = tmp_path / "download.tar.gz"
    await RuntimeArtifactManager._download(
        manager, url, len(payload), hashlib.sha256(payload).hexdigest(), destination
    )
    assert session.seen == [url, asset]
    assert destination.read_bytes() == payload
    assert destination.stat().st_mode & 0o777 == 0o600


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url_target", "size_target", "allowed"),
    [
        (WINDOWS_TARGET, WINDOWS_TARGET, True),
        (WINDOWS_TARGET, "limit", False),
        (TARGET, WINDOWS_TARGET, False),
    ],
)
async def test_codex_download_cap_is_per_target(
    tmp_path, monkeypatch, url_target, size_target, allowed
):
    url = codex.package_url(url_target)
    size = (
        codex.TARGETS[WINDOWS_TARGET].max_archive_size + 1
        if size_target == "limit"
        else codex.TARGETS[size_target].size
    )
    manager = RuntimeArtifactManager(no_workspace, no_runtime, tmp_path / "state")
    reached = []

    def session(**_kwargs):
        reached.append(True)
        raise RuntimeError("network not available in tests")

    monkeypatch.setattr(artifacts.aiohttp, "ClientSession", session)
    with pytest.raises(ArtifactProvisionError) as failure:
        await manager._download(url, size, "0" * 64, tmp_path / "download")
    assert bool(reached) is allowed
    if not allowed:
        assert "outside the allowed limit" in str(failure.value)


@pytest.mark.parametrize(
    "output", ["win32-arm64", "windows-x64", "darwin-arm64", "win32-x64 extra", ""]
)
def test_platform_key_rejects_unpinned_values(output):
    with pytest.raises(ValueError, match="Unsupported workspace platform"):
        RuntimeArtifactManager._platform_key(output)


@pytest.mark.parametrize(
    "change",
    [
        lambda platforms: platforms.pop("win32-x64"),
        lambda platforms: platforms["win32-x64"].update(sha256="0" * 64),
        lambda platforms: platforms["win32-x64"].update(
            url="https://downloads.claude.ai/claude-code-releases/2.1.354/win32-x64/claude"
        ),
        lambda platforms: platforms.update(
            {"win32-arm64": dict(platforms["win32-x64"])}
        ),
    ],
)
def test_claude_win32_manifest_tampering_fails_integrity(tmp_path, change):
    manifest = json.loads(artifacts.ARTIFACT_MANIFEST_PATH.read_text("utf-8"))
    change(manifest["artifacts"]["claude-agent"]["platforms"])
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    with pytest.raises(RuntimeError, match="integrity"):
        RuntimeArtifactManager(
            no_workspace, no_runtime, tmp_path / "state", manifest_path=path
        )


@pytest.mark.asyncio
async def test_oversized_download_is_rejected_before_network(tmp_path, monkeypatch):
    manager = RuntimeArtifactManager(
        running("container-1"),
        no_runtime,
        tmp_path / "runner-state",
    )
    monkeypatch.setattr(
        artifacts.aiohttp,
        "ClientSession",
        lambda **_kwargs: pytest.fail("oversized request reached the network"),
    )

    with pytest.raises(
        ArtifactProvisionError, match="size is outside the allowed limit"
    ):
        await manager._download(
            "https://downloads.claude.ai/claude-code-releases/2.1.354/linux-x64/claude",
            artifacts.ARTIFACT_MAX_DOWNLOAD_SIZE + 1,
            "0" * 64,
            tmp_path / "uncreated" / "download",
        )


_CLAUDE_URL = (
    "https://downloads.claude.ai/claude-code-releases/2.1.354/linux-x64/claude"
)


def _transfers(tmp_path: Path, **options: Any) -> RuntimeArtifactManager:
    return RuntimeArtifactManager(
        no_workspace, no_runtime, tmp_path / "state", **options
    )


def test_a_start_removes_the_downloads_a_kill_interrupted(tmp_path) -> None:
    transfers = _transfers(tmp_path)
    transfers.remove_partial_downloads()  # Nothing was ever downloaded.
    cache = transfers._safe_cache_dirs("linux-x64", "d" * 64)
    (cache / "claude").touch()
    (cache / ".download-x1y2").touch()
    transfers.remove_partial_downloads()
    assert [path.name for path in cache.iterdir()] == ["claude"]


@pytest.mark.parametrize(
    "root",
    [
        "relative/runtimes",
        "/opt//runtimes",
        "/opt/./runtimes",
        "/opt/../etc",
        "/opt/run times",
        "/opt/run;times",
        "/opt/",
    ],
)
def test_the_guest_root_is_a_plain_absolute_path(tmp_path, root) -> None:
    with pytest.raises(ValueError, match="Invalid guest runtime root"):
        _transfers(tmp_path, guest_runtime_root=root)
    assert _transfers(tmp_path, guest_runtime_root="/opt/open_curia-1")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (None, "manifest unavailable"),
        (lambda manifest: "{broken", "manifest unavailable"),
        (lambda manifest: {**manifest, "schema_version": 2}, "Unsupported"),
        (
            lambda manifest: {
                **manifest,
                "artifacts": {
                    **manifest["artifacts"],
                    "codex-agent": {**manifest["artifacts"]["codex-agent"], "x": 1},
                },
            },
            "Codex artifact manifest integrity",
        ),
    ],
)
def test_a_damaged_manifest_is_refused(tmp_path, change, message) -> None:
    path = tmp_path / "manifest.json"
    if change is not None:
        manifest = json.loads(artifacts.ARTIFACT_MANIFEST_PATH.read_text("utf-8"))
        changed = change(manifest)
        path.write_text(changed if isinstance(changed, str) else json.dumps(changed))
    with pytest.raises(RuntimeError, match=message):
        _transfers(tmp_path, manifest_path=path)


def test_the_manifest_lists_exactly_the_pinned_claude_platforms(
    tmp_path, monkeypatch
) -> None:
    pins = {**artifacts.CLAUDE_PLATFORM_PINS, "linux-riscv64": ("0" * 64, 1)}
    monkeypatch.setattr(artifact_transfer, "CLAUDE_PLATFORM_PINS", pins)
    with pytest.raises(RuntimeError, match="integrity"):
        _transfers(tmp_path)


@pytest.mark.parametrize(
    ("url", "size", "message"),
    [
        ("http://downloads.claude.ai/claude-code-releases/x", 1, "not approved"),
        ("https://downloads.claude.ai/other/claude", 1, "not approved"),
        (_CLAUDE_URL, 0, "outside the allowed limit"),
    ],
)
async def test_only_pinned_sources_and_sizes_reach_the_network(
    tmp_path, monkeypatch, url, size, message
) -> None:
    session = DownloadSession()
    session.install(monkeypatch)
    with pytest.raises(ArtifactProvisionError, match=message):
        await _transfers(tmp_path)._download(url, size, "0" * 64, tmp_path / "out")
    assert session.seen == []


@pytest.mark.parametrize(
    ("response", "size", "message"),
    [
        (DownloadResponse(404), 7, "download failed"),
        (DownloadResponse(200, headers={"Content-Length": "8"}), 7, "size mismatch"),
        (DownloadResponse(200, payload=b"release!"), 7, "exceeded its size limit"),
        (DownloadResponse(200, payload=b"releas"), 7, "incomplete"),
        # A Claude download never follows a redirect.
        (DownloadResponse(302, headers={"Location": _CLAUDE_URL}), 7, "failed"),
    ],
)
async def test_a_download_publishes_exactly_the_expected_bytes_or_nothing(
    tmp_path, monkeypatch, response, size, message
) -> None:
    session = DownloadSession(response)
    session.install(monkeypatch)
    destination = tmp_path / "claude"
    digest = hashlib.sha256(b"release").hexdigest()
    with pytest.raises(ArtifactProvisionError, match=message):
        await _transfers(tmp_path)._download(_CLAUDE_URL, size, digest, destination)
    assert session.seen == [_CLAUDE_URL]
    assert not destination.exists()
    assert not list(tmp_path.glob(".download-*"))


async def test_a_pinned_download_is_published_privately(tmp_path, monkeypatch) -> None:
    DownloadSession(DownloadResponse(200, headers={"Content-Length": "7"})).install(
        monkeypatch
    )
    destination = tmp_path / "claude"
    digest = hashlib.sha256(b"release").hexdigest()
    with structlog.testing.capture_logs() as logs:
        await _transfers(tmp_path)._download(_CLAUDE_URL, 7, digest, destination)
    assert destination.read_bytes() == b"release"
    assert destination.stat().st_mode & 0o777 == 0o600
    # A slow download is the longest wait of a first run: the log explains it.
    [entry] = logs
    assert entry.pop("seconds") >= 0
    assert entry == {
        "event": "runtime_artifact_downloaded",
        "url": _CLAUDE_URL,
        "size": 7,
        "log_level": "info",
    }


@pytest.mark.parametrize(
    ("location", "followed"),
    [
        ("http://release-assets.githubusercontent.com/a", False),
        ("https://release-assets.githubusercontent.com.attacker.invalid/a", False),
        ("https://user:pass@release-assets.githubusercontent.com/a", False),
        ("https://token@release-assets.githubusercontent.com/a", False),
        ("https://release-assets.githubusercontent.com:8443/a", False),
        ("https://release-assets.githubusercontent.com:443/a", True),
    ],
)
async def test_codex_follows_only_the_github_asset_redirect(
    setup_codex, tmp_path, monkeypatch, location, followed
) -> None:
    manager, _, _ = setup_codex
    url = codex.manifest_entry()["platforms"]["linux-x64"]["url"]
    payload = b"asset"
    session = DownloadSession(
        DownloadResponse(302, headers={"Location": location}),
        DownloadResponse(200, payload=payload),
    )
    session.install(monkeypatch)
    destination = tmp_path / "codex.tar.gz"
    digest = hashlib.sha256(payload).hexdigest()
    if followed:
        await RuntimeArtifactManager._download(
            manager, url, len(payload), digest, destination
        )
        assert destination.read_bytes() == payload
    else:
        with pytest.raises(ArtifactProvisionError, match="redirect is not approved"):
            await RuntimeArtifactManager._download(
                manager, url, len(payload), digest, destination
            )
    assert session.seen == ([url, location] if followed else [url])


def test_the_cache_is_private_and_refuses_redirection(tmp_path) -> None:
    previous = os.umask(0o022)
    try:
        transfers = _transfers(tmp_path)
        cache = transfers._safe_cache_dirs("linux-x64", "a" * 64)
        assert cache == tmp_path / "state/artifacts/claude-agent/2.1.354/linux-x64" / (
            "a" * 64
        )
        for directory in (cache, *list(cache.parents)[:4]):
            assert directory.stat().st_mode & 0o777 == 0o700
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (cache.parent / ("b" * 64)).symlink_to(elsewhere)
        with pytest.raises(ArtifactProvisionError, match="unsafe"):
            transfers._safe_cache_dirs("linux-x64", "b" * 64)
        (cache.parent / ("c" * 64)).write_text("not a folder")
        with pytest.raises(ArtifactProvisionError, match="unsafe"):
            transfers._safe_cache_dirs("linux-x64", "c" * 64)
        assert list(elsewhere.iterdir()) == []
    finally:
        os.umask(previous)


def test_only_regular_cache_files_are_hashed(tmp_path) -> None:
    binary = tmp_path / "claude"
    binary.write_bytes(b"release")
    (tmp_path / "link").symlink_to(binary)
    hash_file = RuntimeArtifactManager._hash_file
    assert hash_file(binary) == hashlib.sha256(b"release").hexdigest()
    assert hash_file(tmp_path / "link") is None
    assert hash_file(tmp_path) is None
    assert hash_file(tmp_path / "missing") is None


class _Upload(FakeRuntime):
    """Collects an uploaded archive and the size of every block of it."""

    def __init__(self) -> None:
        self.blocks: list[int] = []
        self.archive = b""

    @override
    async def put_archive(
        self, instance_id: str, path: str, data: bytes | AsyncIterable[bytes]
    ) -> None:
        assert (instance_id, path) == ("guest", GUEST_TMP)
        assert not isinstance(data, bytes)
        async for block in data:
            self.blocks.append(len(block))
            self.archive += block


async def test_uploads_stream_private_members_in_bounded_blocks(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(artifact_transfer, "_UPLOAD_BLOCK_SIZE", 1024)
    contents = {"a" * 120: os.urandom(3000), "upload-2": b"", "upload-3": bytes(512)}
    files = {name: tmp_path / name for name in contents}
    for name, path in files.items():
        path.write_bytes(contents[name])
    upload = _Upload()

    with structlog.testing.capture_logs() as logs:
        await RuntimeArtifactManager._put_files(upload, "guest", files)

    # Headers of long names take three TAR blocks; no file is ever read whole.
    assert max(upload.blocks) <= 3 * tarfile.BLOCKSIZE
    assert len(upload.archive) % tarfile.BLOCKSIZE == 0
    with tarfile.open(fileobj=io.BytesIO(upload.archive)) as tar:
        members = tar.getmembers()
        assert [(m.name, m.mode) for m in members] == [(n, 0o600) for n in contents]
        for member in members:
            extracted = tar.extractfile(member)
            assert extracted is not None
            assert extracted.read() == contents[member.name]
    [entry] = logs
    assert entry.pop("seconds") >= 0
    assert entry == {
        "event": "runtime_artifact_uploaded",
        "instance_id": "guest",
        "files": sorted(contents),
        "log_level": "info",
    }


async def test_a_cached_file_that_shrinks_during_its_upload_fails(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(artifact_transfer, "_UPLOAD_BLOCK_SIZE", 1024)
    binary = tmp_path / "claude"
    binary.write_bytes(bytes(1024 * 1024))
    blocks = artifact_transfer._archive_blocks({"upload": binary})
    async with aclosing(blocks):
        await anext(blocks)
        os.truncate(binary, 0)
        with pytest.raises(ArtifactProvisionError, match="size mismatch"):
            async for _block in blocks:
                pass


def test_the_cache_lock_is_exclusive_across_descriptors(tmp_path) -> None:
    lock = tmp_path / "cache.lock"
    lock.write_text("")
    lock.chmod(0o644)
    first = _try_lock(lock)
    assert first is not None
    try:
        assert lock.stat().st_mode & 0o777 == 0o600
        assert _try_lock(lock) is None
    finally:
        os.close(first)
    again = _try_lock(lock)
    assert again is not None
    os.close(again)


class GuestCommands(FakeRuntime):
    """Records guest commands; answers or fails as told."""

    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.commands: list[list[str]] = []

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        self.commands.append(command.argv)
        if self.failure is not None:
            raise self.failure
        return 0, ""


async def test_a_staged_archive_is_removed_without_path_interpolation(tmp_path) -> None:
    transfers = _transfers(tmp_path)
    guest = GuestCommands()
    source = "/workspace/.upload; rm -rf /"
    await transfers._cleanup_guest_archive(guest, "guest", source)
    assert guest.commands == [
        ["sh", "-c", 'rm -f -- "$1"', "opencuria-artifact-cleanup", source]
    ]
    failing = GuestCommands(RuntimeError("guest gone: secret output"))
    with structlog.testing.capture_logs() as logs:
        await transfers._cleanup_guest_archive(failing, "guest", source)
    assert logs == [
        {"event": "runtime_artifact_temp_cleanup_unverified", "log_level": "warning"}
    ]


async def test_a_guest_operation_outliving_its_caller_is_settled_and_reported(
    tmp_path,
) -> None:
    transfers = _transfers(tmp_path)
    release = asyncio.Event()

    async def operation() -> str:
        await release.wait()
        raise OSError("secret guest output")

    with structlog.testing.capture_logs() as logs:
        call = asyncio.create_task(
            transfers._complete_guest_operation(operation(), timeout=5)
        )
        await asyncio.sleep(0)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        [settlement] = transfers._background_guest_tasks
        release.set()
        await settlement
    assert logs == [
        {
            "event": "runtime_artifact_guest_operation_failed",
            "error_type": "OSError",
            "log_level": "warning",
        }
    ]
    assert not transfers._background_guest_tasks


async def test_a_hung_guest_operation_times_out_and_is_cancelled(tmp_path) -> None:
    transfers = _transfers(tmp_path)
    started = asyncio.Event()

    async def hang() -> None:
        started.set()
        await asyncio.Event().wait()

    operation = asyncio.ensure_future(hang())
    with structlog.testing.capture_logs() as logs:
        with pytest.raises(asyncio.TimeoutError):
            await transfers._complete_guest_operation(operation, timeout=0.01)
        [settlement] = transfers._background_guest_tasks
        await settlement
    assert operation.cancelled()
    assert [e["error_type"] for e in logs] == ["TimeoutError"]


def test_the_codex_installer_gets_policy_free_arguments(tmp_path) -> None:
    transfers = _transfers(tmp_path, guest_runtime_root="/opt/runtimes")
    argv = transfers._codex_guest_command(
        "install", "/workspace/.upload", "d" * 64, "linux-x64", {"b": "2", "a": "1"}
    )
    assert argv[:2] == ["python3", "-c"]
    assert argv[2] == Path(codex.__file__).read_text()
    assert argv[3:] == [
        "install",
        "/workspace/.upload",
        "d" * 64,
        "/opt/runtimes",
        codex.target_for_platform("linux-x64"),
        '{"a":"1","b":"2"}',
    ]

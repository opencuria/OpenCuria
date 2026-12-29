"""Verified manifest, host download cache and guest uploads of artifacts."""

from __future__ import annotations

import asyncio
import copy
import fcntl
import hashlib
import io
import json
import os
import stat
import tarfile
import tempfile
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlparse

import aiohttp
import structlog

from src.models import WorkspaceInfo
from src.runtime.base import PROBE_OUTPUT_LIMIT, RuntimeBackend
from src.runtime.fencing import InteractionFence
from src.runtime.guest_paths import GUEST_TMP

from . import codex_artifact, computer_use_artifact
from .spec import (
    ARTIFACT_DOWNLOAD_CHUNK_SIZE,
    ARTIFACT_DOWNLOAD_TIMEOUT,
    ARTIFACT_GUEST_ROOT,
    ARTIFACT_MANIFEST_PATH,
    ARTIFACT_MAX_DOWNLOAD_SIZE,
    CLAUDE_ARTIFACT_SPEC_SHA256,
    CLAUDE_PLATFORM_PINS,
    CLAUDE_RELEASE_MANIFEST_SHA256,
    CLAUDE_RELEASES,
    CLAUDE_VERSION,
    GUEST_PLATFORM_PROBE,
    ArtifactProvisionError,
    ArtifactRequestError,
)

logger = structlog.get_logger(__name__)

_Result = TypeVar("_Result")

#: Bytes of a cached artifact read into memory at a time while uploading it.
_UPLOAD_BLOCK_SIZE = 1024 * 1024

#: Fingerprint of the key that signs Claude Code release manifests.
_CLAUDE_SIGNING_FINGERPRINT = "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"
#: The release signature's digest.
_CLAUDE_SIGNATURE_SHA256 = (
    "39463a0bea4cb06866ccecae8df2f5cda04477b3ba7d66454edfc80bf44e68e9"
)


def _valid_guest_root(root: str) -> bool:
    """Whether *root* is a plain absolute guest path without dot segments."""
    return (
        root.startswith("/")
        and not any(part in {"", ".", ".."} for part in root.split("/")[1:])
        and all(char.isalnum() or char in "/_-" for char in root)
    )


def _load_manifest(path: Path) -> dict[str, Any]:
    """Read the shipped artifact manifest and check its pinned entries."""
    try:
        manifest: dict[str, Any] = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("Runtime artifact manifest unavailable") from exc
    if manifest.get("schema_version") != 1:
        raise RuntimeError("Unsupported runtime artifact manifest")
    if (
        manifest.get("artifacts", {}).get("codex-agent")
        != codex_artifact.manifest_entry()
    ):
        raise RuntimeError("Codex artifact manifest integrity check failed")
    if not _claude_entry_pinned(manifest):
        raise RuntimeError("Runtime artifact manifest integrity check failed")
    return manifest


def _claude_entry_pinned(manifest: dict[str, Any]) -> bool:
    """Whether the Claude entry is the pinned, signed ``CLAUDE_VERSION`` release."""
    entry = manifest.get("artifacts", {}).get("claude-agent", {})
    canonical = copy.deepcopy(manifest)
    canonical["artifacts"]["claude-agent"]["manifest_sha256"] = "x"
    canonical_bytes = (json.dumps(canonical, indent=2) + "\n").encode()
    expected = {
        "manifest_sha256": CLAUDE_ARTIFACT_SPEC_SHA256,
        "release_manifest_sha256": CLAUDE_RELEASE_MANIFEST_SHA256,
        "signing_fingerprint": _CLAUDE_SIGNING_FINGERPRINT,
        "version": CLAUDE_VERSION,
        "manifest_url": CLAUDE_RELEASES + "manifest.json",
        "signature_url": CLAUDE_RELEASES + "manifest.json.sig",
        "signature_sha256": _CLAUDE_SIGNATURE_SHA256,
    }
    return (
        hashlib.sha256(canonical_bytes).hexdigest() == CLAUDE_ARTIFACT_SPEC_SHA256
        and all(entry.get(key) == value for key, value in expected.items())
        and set(entry.get("platforms", {})) == set(CLAUDE_PLATFORM_PINS)
    )


def _approve_source(url: str, expected_size: int) -> bool:
    """Check a download against the pinned sources; return whether it is Codex."""
    codex_limits = codex_artifact.archive_size_limits()
    node_urls = {
        spec["url"]
        for spec in computer_use_artifact.manifest_entry()["platforms"].values()
    }
    if (
        not url.startswith("https://downloads.claude.ai/claude-code-releases/")
        and url not in codex_limits
        and url not in node_urls
    ):
        raise ArtifactProvisionError("Artifact source is not approved")
    if url in codex_limits and expected_size > codex_limits[url]:
        raise ArtifactProvisionError("Artifact size is outside the allowed limit")
    if expected_size <= 0 or expected_size > ARTIFACT_MAX_DOWNLOAD_SIZE:
        raise ArtifactProvisionError("Artifact size is outside the allowed limit")
    return url in codex_limits


def _failure_name(task: asyncio.Future[Any]) -> str | None:
    """Return the exception type a finished task ended with, if any."""
    if task.cancelled():
        return None
    error = task.exception()
    return None if error is None else type(error).__name__


def _fsync_directory(path: Path) -> None:
    """Persist the entries of directory *path*."""
    dir_fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _try_lock(lock_path: Path) -> int | None:
    """Return a descriptor holding the exclusive cache lock, if it is free."""
    fd = os.open(
        lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600
    )
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


async def _archive_blocks(files: Mapping[str, Path]) -> AsyncGenerator[bytes, None]:
    """Yield a TAR of owner-only files, holding one block of them at a time."""
    for name, path in files.items():
        entry = tarfile.TarInfo(name)
        entry.mode = 0o600
        with path.open("rb") as source:
            entry.size = remaining = os.fstat(source.fileno()).st_size
            yield entry.tobuf()
            while remaining:
                block = await asyncio.to_thread(
                    source.read, min(remaining, _UPLOAD_BLOCK_SIZE)
                )
                if not block:
                    raise ArtifactProvisionError("Artifact cache size mismatch")
                remaining -= len(block)
                yield block
        yield bytes(-entry.size % tarfile.BLOCKSIZE)
    yield bytes(2 * tarfile.BLOCKSIZE)


class ArtifactTransfers:
    """Download pinned artifacts once and stage them in guests safely."""

    def __init__(
        self,
        get_cached: Callable[[uuid.UUID], WorkspaceInfo],
        get_runtime: Callable[[uuid.UUID], RuntimeBackend],
        state_dir: str | Path,
        *,
        manifest_path: str | Path | None = None,
        guest_runtime_root: str = ARTIFACT_GUEST_ROOT,
    ) -> None:
        self._get_cached = get_cached
        self._get_runtime = get_runtime
        self._state_dir = Path(state_dir).expanduser()
        if not _valid_guest_root(guest_runtime_root):
            raise ValueError("Invalid guest runtime root")
        self._guest_runtime_root = guest_runtime_root
        self._manifest_path = Path(manifest_path or ARTIFACT_MANIFEST_PATH)
        self.capture_fence: InteractionFence | None = None
        self._locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        self._locks_guard = asyncio.Lock()
        self._guest_locks: dict[tuple[uuid.UUID, str], asyncio.Lock] = {}
        self._background_guest_tasks: set[asyncio.Task[Any]] = set()
        #: Hashes of the files in inspected packages, by pinned archive digest.
        self._package_hashes: dict[str, dict[str, str]] = {}
        self._manifest = _load_manifest(self._manifest_path)
        self._manifest["artifacts"]["computer-use"] = (
            computer_use_artifact.manifest_entry()
        )

    @staticmethod
    def _platform_key(output: str) -> str:
        """Validate the guest's fixed platform-probe result."""
        value = output.strip()
        if value not in {
            "linux-x64",
            "linux-arm64",
            "linux-x64-musl",
            "linux-arm64-musl",
            "win32-x64",
        }:
            raise ArtifactRequestError("Unsupported workspace platform")
        return value

    async def _guest_platform(self, runtime: RuntimeBackend, instance_id: str) -> str:
        try:
            code, output = await asyncio.wait_for(
                runtime.exec_command_wait(
                    instance_id,
                    ["sh", "-c", GUEST_PLATFORM_PROBE],
                    max_output=PROBE_OUTPUT_LIMIT,
                ),
                timeout=30,
            )
        except Exception as exc:
            raise ArtifactProvisionError("Workspace platform detection failed") from exc
        if code != 0:
            raise ArtifactRequestError("Unsupported workspace platform")
        return self._platform_key(output)

    def _safe_cache_dirs(
        self,
        platform_key: str,
        digest: str,
        artifact_id: str = "claude-agent",
        version: str = CLAUDE_VERSION,
    ) -> Path:
        """Create private cache directories, refusing symlinked components."""
        # The configured state directory is operator-controlled; the artifact
        # subtree is runner-owned and must not redirect writes through symlinks.
        self._state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self._state_dir.is_symlink() or not self._state_dir.is_dir():
            raise ArtifactProvisionError("Artifact cache path is unsafe")
        current = self._state_dir
        if current.is_symlink() or not current.is_dir():
            raise ArtifactProvisionError("Artifact cache path is unsafe")
        for piece in ("artifacts", artifact_id, version, platform_key, digest):
            current = current / piece
            try:
                mode = current.lstat().st_mode
                if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                    raise ArtifactProvisionError("Artifact cache path is unsafe")
            except FileNotFoundError:
                try:
                    current.mkdir(mode=0o700)
                    current.chmod(0o700)
                except FileExistsError:
                    mode = current.lstat().st_mode
                    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                        raise ArtifactProvisionError(
                            "Artifact cache path is unsafe"
                        ) from None
        return current

    def remove_partial_downloads(self) -> None:
        """Remove what a hard stop of the last process interrupted (blocking)."""
        for partial in self._state_dir.glob("artifacts/*/*/*/*/.download-*"):
            partial.unlink(missing_ok=True)

    async def _download(
        self, url: str, expected_size: int, expected_digest: str, destination: Path
    ) -> None:
        """Stream one fixed URL to an atomic, checksum-verified cache file."""
        codex = _approve_source(url, expected_size)
        fd, temp_name = tempfile.mkstemp(prefix=".download-", dir=destination.parent)
        temp_path = Path(temp_name)
        started = time.monotonic()
        try:
            with os.fdopen(fd, "wb") as output:
                async with (
                    aiohttp.ClientSession(timeout=ARTIFACT_DOWNLOAD_TIMEOUT) as session,
                    self._download_response(session, url, codex=codex) as response,
                ):
                    digest = await self._receive(response, output, expected_size)
                output.flush()
                await asyncio.to_thread(os.fsync, output.fileno())
            if digest != expected_digest:
                raise ArtifactProvisionError("Artifact checksum mismatch")
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, destination)
            _fsync_directory(destination.parent)
            logger.info(
                "runtime_artifact_downloaded",
                url=url,
                size=expected_size,
                seconds=round(time.monotonic() - started, 1),
            )
        except ArtifactProvisionError:
            raise
        except Exception as exc:
            raise ArtifactProvisionError("Artifact download failed") from exc
        finally:
            await asyncio.to_thread(temp_path.unlink, missing_ok=True)

    @staticmethod
    async def _receive(
        response: aiohttp.ClientResponse, output: io.BufferedWriter, expected_size: int
    ) -> str:
        """Write exactly *expected_size* body bytes; return their SHA-256."""
        if response.status != 200:
            raise ArtifactProvisionError("Artifact download failed")
        length = response.headers.get("Content-Length")
        if length is not None and int(length) != expected_size:
            raise ArtifactProvisionError("Artifact download size mismatch")
        digest = hashlib.sha256()
        received = 0
        async for chunk in response.content.iter_chunked(ARTIFACT_DOWNLOAD_CHUNK_SIZE):
            received += len(chunk)
            if received > expected_size:
                raise ArtifactProvisionError(
                    "Artifact download exceeded its size limit"
                )
            digest.update(chunk)
            output.write(chunk)
        if received != expected_size:
            raise ArtifactProvisionError("Artifact download was incomplete")
        return digest.hexdigest()

    @staticmethod
    @asynccontextmanager
    async def _download_response(
        session: aiohttp.ClientSession, url: str, *, codex: bool
    ) -> AsyncGenerator[aiohttp.ClientResponse, None]:
        """Allow only GitHub's fixed HTTPS release-asset redirect for Codex."""
        async with session.get(url, allow_redirects=False) as response:
            if not codex or response.status != 302:
                yield response
                return
            location = response.headers.get("Location", "")
            parsed = urlparse(location)
            if (
                parsed.scheme != "https"
                or parsed.hostname != "release-assets.githubusercontent.com"
                or parsed.username
                or parsed.password
                or parsed.port not in {None, 443}
            ):
                raise ArtifactProvisionError("Artifact redirect is not approved")
            async with session.get(location, allow_redirects=False) as asset:
                yield asset

    @staticmethod
    def _hash_file(path: Path) -> str | None:
        """Hash a regular cache file without following links."""
        try:
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
                return None
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            return digest.hexdigest()
        except OSError:
            return None

    @staticmethod
    async def _put_files(
        runtime: RuntimeBackend, instance_id: str, files: Mapping[str, Path]
    ) -> None:
        """Stream *files* into the guest's temporary directory by upload name."""
        started = time.monotonic()
        async with aclosing(_archive_blocks(files)) as blocks:
            await asyncio.wait_for(
                runtime.put_archive(instance_id, GUEST_TMP, blocks), timeout=600
            )
        logger.info(
            "runtime_artifact_uploaded",
            instance_id=instance_id,
            files=sorted(files),
            seconds=round(time.monotonic() - started, 1),
        )

    async def _complete_guest_operation(
        self, awaitable: Awaitable[_Result], timeout: float
    ) -> _Result:
        """Settle a guest-side-effect command before cancellation can orphan it."""
        operation = asyncio.ensure_future(awaitable)

        async def settle() -> None:
            await asyncio.shield(asyncio.wait({operation}, timeout=timeout))
            if not operation.done():
                operation.cancel()
                logger.warning(
                    "runtime_artifact_guest_operation_failed",
                    error_type="TimeoutError",
                )
            elif failure := _failure_name(operation):
                logger.warning(
                    "runtime_artifact_guest_operation_failed", error_type=failure
                )

        try:
            return await asyncio.wait_for(asyncio.shield(operation), timeout=timeout)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            settlement = asyncio.create_task(settle())
            self._retain_background_task(settlement)
            raise

    async def _settle_cancelled_upload(
        self,
        upload: asyncio.Task[object],
        runtime: RuntimeBackend,
        instance_id: str,
        source: str,
    ) -> None:
        """Wait for an upload to settle, then remove its unique guest archive."""
        await asyncio.wait({upload})
        if failure := _failure_name(upload):
            logger.warning("runtime_artifact_upload_failed", error_type=failure)
        await self._cleanup_guest_archive(runtime, instance_id, source)

    def _retain_background_task(self, task: asyncio.Task[Any]) -> None:
        """Keep cancellation cleanup alive and report failures without secrets."""
        self._background_guest_tasks.add(task)

        def completed(done: asyncio.Task[Any]) -> None:
            self._background_guest_tasks.discard(done)
            if failure := _failure_name(done):
                logger.warning(
                    "runtime_artifact_background_cleanup_failed", error_type=failure
                )

        task.add_done_callback(completed)

    async def _cleanup_guest_archive(
        self, runtime: RuntimeBackend, instance_id: str, source: str
    ) -> None:
        """Remove an uploaded-but-uninstalled archive without path interpolation."""
        try:
            await asyncio.wait_for(
                runtime.exec_command_wait(
                    instance_id,
                    ["sh", "-c", 'rm -f -- "$1"', "opencuria-artifact-cleanup", source],
                    max_output=PROBE_OUTPUT_LIMIT,
                ),
                timeout=10,
            )
        except (RuntimeError, OSError, asyncio.TimeoutError, ValueError):
            logger.warning("runtime_artifact_temp_cleanup_unverified")

    def _provisioning(self, workspace_id: uuid.UUID, artifact_id: str) -> asyncio.Lock:
        """Return the lock that serializes provisioning an artifact in one guest."""
        return self._guest_locks.setdefault((workspace_id, artifact_id), asyncio.Lock())

    @asynccontextmanager
    async def _locked(self, key: tuple[str, str, str]) -> AsyncGenerator[None, None]:
        """Serialize cache publication across tasks and runner processes.

        Every workspace of the runner shares the cache: nothing waits for a guest
        in here, which could keep all others from their agents.
        """
        async with self._locks_guard:
            lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            cache_dir = self._safe_cache_dirs(
                key[2],
                self._manifest["artifacts"][key[0]]["platforms"][key[2]]["sha256"],
                key[0],
                key[1],
            )
            lock_path = cache_dir.parent / (cache_dir.name + ".lock")
            fd = None
            while fd is None:
                fd = await asyncio.to_thread(_try_lock, lock_path)
                if fd is None:
                    await asyncio.sleep(0.05)
            try:
                yield
            finally:
                unlock = asyncio.create_task(
                    asyncio.to_thread(fcntl.flock, fd, fcntl.LOCK_UN)
                )
                try:
                    await asyncio.shield(unlock)
                except asyncio.CancelledError:
                    await asyncio.shield(unlock)
                    raise
                finally:
                    os.close(fd)

    def _codex_guest_command(
        self,
        action: str,
        source: str,
        digest: str,
        platform: str,
        hashes: dict[str, str],
    ) -> list[str]:
        """Send the trusted package installer and expected byte hashes, not policy."""
        return [
            "python3",
            "-c",
            Path(codex_artifact.__file__).read_text(),
            action,
            source,
            digest,
            self._guest_runtime_root,
            codex_artifact.target_for_platform(platform),
            json.dumps(hashes, sort_keys=True, separators=(",", ":")),
        ]

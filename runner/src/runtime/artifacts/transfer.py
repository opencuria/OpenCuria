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
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp
import structlog

from src.runtime.base import PROBE_OUTPUT_LIMIT, RuntimeBackend
from src.services.capture_fence import CaptureFence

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
    GUEST_PLATFORM_PROBE,
    ArtifactProvisionError,
    ArtifactRequestError,
)

logger = structlog.get_logger(__name__)


class ArtifactTransfers:
    """Download pinned artifacts once and stage them in guests safely."""

    def __init__(
        self,
        runtime: RuntimeBackend,
        get_cached: Callable[[uuid.UUID], Any],
        get_runtime: Callable[[uuid.UUID], RuntimeBackend],
        state_dir: str | Path,
        *,
        manifest_path: str | Path | None = None,
        guest_runtime_root: str = ARTIFACT_GUEST_ROOT,
    ) -> None:
        self._runtime = runtime
        self._get_cached = get_cached
        self._get_runtime = get_runtime
        self._state_dir = Path(state_dir).expanduser()
        self._cache_root = self._state_dir / "artifacts"
        if (
            not isinstance(guest_runtime_root, str)
            or not guest_runtime_root.startswith("/")
            or any(
                part in {"", ".", ".."} for part in guest_runtime_root.split("/")[1:]
            )
            or not all(char.isalnum() or char in "/_-" for char in guest_runtime_root)
        ):
            raise ValueError("Invalid guest runtime root")
        self._guest_runtime_root = guest_runtime_root
        self._manifest_path = Path(manifest_path or ARTIFACT_MANIFEST_PATH)
        self.capture_fence: CaptureFence | None = None
        self._locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        self._locks_guard = asyncio.Lock()
        self._background_guest_tasks: set[asyncio.Task] = set()
        try:
            raw_manifest = self._manifest_path.read_bytes()
            self._manifest = json.loads(raw_manifest.decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise RuntimeError("Runtime artifact manifest unavailable") from exc
        if self._manifest.get("schema_version") != 1:
            raise RuntimeError("Unsupported runtime artifact manifest")
        if (
            self._manifest.get("artifacts", {}).get("codex-agent")
            != codex_artifact.manifest_entry()
        ):
            raise RuntimeError("Codex artifact manifest integrity check failed")
        manifest_entry = self._manifest.get("artifacts", {}).get("claude-agent", {})
        canonical_manifest = copy.deepcopy(self._manifest)
        canonical_manifest["artifacts"]["claude-agent"]["manifest_sha256"] = "x"
        canonical_bytes = (json.dumps(canonical_manifest, indent=2) + "\n").encode()
        if (
            hashlib.sha256(canonical_bytes).hexdigest() != CLAUDE_ARTIFACT_SPEC_SHA256
            or manifest_entry.get("manifest_sha256") != CLAUDE_ARTIFACT_SPEC_SHA256
            or manifest_entry.get("release_manifest_sha256")
            != CLAUDE_RELEASE_MANIFEST_SHA256
            or manifest_entry.get("signing_fingerprint")
            != "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"
            or manifest_entry.get("version") != "2.1.321"
            or manifest_entry.get("manifest_url")
            != "https://downloads.claude.ai/claude-code-releases/2.1.321/manifest.json"
            or manifest_entry.get("signature_url")
            != "https://downloads.claude.ai/claude-code-releases/2.1.321/manifest.json.sig"
            or manifest_entry.get("signature_sha256")
            != "0270d98c48cb12c9f956e55d3b0cbae10d7e239f1362bf0ccfaf16c59b20e8a6"
            or set(manifest_entry.get("platforms", {})) != set(CLAUDE_PLATFORM_PINS)
        ):
            raise RuntimeError("Runtime artifact manifest integrity check failed")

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
        version: str = "2.1.321",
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
                        raise ArtifactProvisionError("Artifact cache path is unsafe")
        return current

    async def _download(
        self, url: str, expected_size: int, expected_digest: str, destination: Path
    ) -> None:
        """Stream one fixed URL to an atomic, checksum-verified cache file."""
        codex_limits = codex_artifact.archive_size_limits()
        if (
            not url.startswith("https://downloads.claude.ai/claude-code-releases/")
            and url not in codex_limits
            and url
            not in {
                s["url"]
                for s in computer_use_artifact.manifest_entry()["platforms"].values()
            }
        ):
            raise ArtifactProvisionError("Artifact source is not approved")
        if url in codex_limits and expected_size > codex_limits[url]:
            raise ArtifactProvisionError("Artifact size is outside the allowed limit")
        if expected_size <= 0 or expected_size > ARTIFACT_MAX_DOWNLOAD_SIZE:
            raise ArtifactProvisionError("Artifact size is outside the allowed limit")
        fd, temp_name = tempfile.mkstemp(prefix=".download-", dir=destination.parent)
        temp_path = Path(temp_name)
        digest = hashlib.sha256()
        received = 0
        try:
            with os.fdopen(fd, "wb") as output:
                async with (
                    aiohttp.ClientSession(timeout=ARTIFACT_DOWNLOAD_TIMEOUT) as session,
                    self._download_response(
                        session, url, url in codex_limits
                    ) as response,
                ):
                    if response.status != 200:
                        raise ArtifactProvisionError("Artifact download failed")
                    length = response.headers.get("Content-Length")
                    if length is not None and int(length) != expected_size:
                        raise ArtifactProvisionError("Artifact download size mismatch")
                    async for chunk in response.content.iter_chunked(
                        ARTIFACT_DOWNLOAD_CHUNK_SIZE
                    ):
                        received += len(chunk)
                        if received > expected_size:
                            raise ArtifactProvisionError(
                                "Artifact download exceeded its size limit"
                            )
                        digest.update(chunk)
                        output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            if received != expected_size:
                raise ArtifactProvisionError("Artifact download was incomplete")
            if digest.hexdigest() != expected_digest:
                raise ArtifactProvisionError("Artifact checksum mismatch")
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, destination)
            dir_fd = os.open(
                destination.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            )
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except ArtifactProvisionError:
            raise
        except Exception as exc:
            raise ArtifactProvisionError("Artifact download failed") from exc
        finally:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass

    @staticmethod
    @asynccontextmanager
    async def _download_response(session, url: str, codex: bool):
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
    def _make_archive(path: Path, archive_name: str) -> bytes:
        """Build a TAR archive without separately loading the source binary."""
        archive = io.BytesIO()
        with path.open("rb") as source, tarfile.open(fileobj=archive, mode="w") as tar:
            info = tarfile.TarInfo(archive_name)
            info.mode = 0o600
            info.size = path.stat().st_size
            tar.addfile(info, source)
        return archive.getvalue()

    async def _complete_guest_operation(self, awaitable, timeout: float):
        """Settle a guest-side-effect command before cancellation can orphan it."""
        operation = asyncio.create_task(awaitable)

        async def settle() -> None:
            try:
                await asyncio.shield(asyncio.wait_for(operation, timeout=timeout))
            except Exception as exc:
                logger.warning(
                    "runtime_artifact_guest_operation_failed",
                    error_type=type(exc).__name__,
                )

        try:
            return await asyncio.wait_for(asyncio.shield(operation), timeout=timeout)
        except asyncio.CancelledError:
            settlement = asyncio.create_task(settle())
            self._retain_background_task(settlement)
            raise
        except asyncio.TimeoutError:
            settlement = asyncio.create_task(settle())
            self._retain_background_task(settlement)
            raise

    async def _settle_cancelled_upload(
        self,
        upload: asyncio.Task,
        runtime: RuntimeBackend,
        instance_id: str,
        source: str,
    ) -> None:
        """Wait for an upload to settle, then remove its unique guest archive."""
        try:
            await asyncio.shield(upload)
        except Exception as exc:
            logger.warning(
                "runtime_artifact_upload_failed", error_type=type(exc).__name__
            )
        await self._cleanup_guest_archive(runtime, instance_id, source)

    def _retain_background_task(self, task: asyncio.Task) -> None:
        """Keep cancellation cleanup alive and report failures without secrets."""
        self._background_guest_tasks.add(task)

        def completed(done: asyncio.Task) -> None:
            self._background_guest_tasks.discard(done)
            try:
                done.result()
            except Exception as exc:
                logger.warning(
                    "runtime_artifact_background_cleanup_failed",
                    error_type=type(exc).__name__,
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

    @asynccontextmanager
    async def _locked(self, key: tuple[str, str, str]):
        """Serialize cache publication across tasks and runner processes."""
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

            def try_acquire() -> int | None:
                fd = os.open(
                    lock_path,
                    os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                )
                try:
                    os.fchmod(fd, 0o600)
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return fd
                except BlockingIOError:
                    os.close(fd)
                    return None
                except BaseException:
                    os.close(fd)
                    raise

            fd = None
            while fd is None:
                fd = await asyncio.to_thread(try_acquire)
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

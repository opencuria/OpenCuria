"""Provision pinned, workspace-local runtime artifacts without agent logic."""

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

from ..services.capture_fence import CaptureFence, live_interaction
from . import codex_artifact, computer_use_artifact
from .base import COMMAND_OUTPUT_LIMIT, PROBE_OUTPUT_LIMIT, RuntimeBackend

logger = structlog.get_logger(__name__)

ARTIFACT_MANIFEST_PATH = Path(__file__).with_name("artifact_manifest.json")
ARTIFACT_DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=600, connect=20, sock_read=60)
ARTIFACT_DOWNLOAD_CHUNK_SIZE = 1024 * 1024
ARTIFACT_MAX_DOWNLOAD_SIZE = 352 * 1024 * 1024
ARTIFACT_GUEST_ROOT = "/opt/opencuria/runtimes"
CLAUDE_RELEASE_MANIFEST_SHA256 = (
    "d073d63928081951b871b35780d7abc83c26fa9b8b97f1ace64fc90d4591d325"
)
# Canonical hash of artifact_manifest.json with this field replaced by "x".
CLAUDE_ARTIFACT_SPEC_SHA256 = (
    "1bd56c51074c9a2a3d62ef82a7f072b0db8c74bb521f2732178118fe09ec74b0"
)
CLAUDE_PLATFORM_PINS = {
    "linux-x64": (
        "426c33815ca6645a772f722fbff10dbf2cbdb124a8aeab733c1365dbf8bbf61f",
        341910032,
    ),
    "linux-arm64": (
        "6bea0633074627ba79328e00115ed0588c3acf906a8463612b25db696dbfd3f0",
        341501368,
    ),
    "linux-x64-musl": (
        "efc4a3d94daf10c550cde589a4add37f67519be54252ba88f27e9627f7ad62b4",
        328366664,
    ),
    "linux-arm64-musl": (
        "d223ea603b4fe8521d35a47f1972fbb36f1028a40927f16160e6258e0b92d597",
        325808392,
    ),
    "win32-x64": (
        "e6dae5fc45902b15751f2591a02f51760351c4788c5fd8291b3f1443d40c13a4",
        346487456,
    ),
}


def claude_binary_name(platform_key: str) -> str:
    """Name of the release binary; native Windows programs need ``.exe``."""
    return "claude.exe" if platform_key.startswith("win32-") else "claude"


# This is executed inside the guest; its only output is the platform key.
# Windows guests run it in MSYS2 (Cygwin runtime), whose uname reports MSYS_NT-*.
_GUEST_PLATFORM_PROBE = """\
set -eu
case "$(uname -s)" in
    MSYS_NT-*|CYGWIN_NT-*)
        [ "$(uname -m)" = x86_64 ] || exit 1
        printf 'win32-x64\\n'
        exit 0
        ;;
esac
[ "$(uname -s)" = Linux ] || exit 1
case "$(uname -m)" in
    x86_64|amd64) arch=x64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) exit 1 ;;
esac
if [ -e /lib/libc.musl-x86_64.so.1 ] || [ -e /lib/libc.musl-aarch64.so.1 ] || (command -v ldd >/dev/null 2>&1 && ldd /bin/ls 2>&1 | grep -qi musl); then
    libc=-musl
else
    libc=
fi
printf 'linux-%s%s\\n' "$arch" "$libc"
"""

# Fixed shell installer; paths and expected values are manager-generated.
# It hashes a staged file, validates the real version and publishes through a
# same-directory hard-link so a concurrent/active binary is never replaced.
# The binary name is "claude" or, on Windows guests, "claude.exe": Windows only
# executes native programs whose name ends in .exe, so the stage keeps it too.
_GUEST_VERIFY = r"""\
set -eu
runtime_root=$1 digest=$2 version=$3 binary=$4
case "$binary" in claude|claude.exe) ;; *) exit 4 ;; esac
case "$runtime_root" in /*) ;; *) exit 4 ;; esac
case "$runtime_root" in *[!A-Za-z0-9/_-]*|*/../*|*/..) exit 4 ;; esac
path=$runtime_root
while [ "$path" != / ]; do
    [ ! -L "$path" ] || exit 4
    [ -d "$path" ] || exit 4
    path=${path%/*}
    [ -n "$path" ] || path=/
done
root=$runtime_root/claude-agent
version_dir=$root/$version
final=$version_dir/$binary
[ -d "$root" ] && [ ! -L "$root" ] || exit 4
[ -d "$version_dir" ] && [ ! -L "$version_dir" ] || exit 4
[ -f "$final" ] && [ ! -L "$final" ] || exit 4
[ "$(sha256sum "$final" | cut -d ' ' -f 1)" = "$digest" ] || exit 4
output=$("$final" --version 2>/dev/null) || exit 4
[ "${output%% *}" = "$version" ] || exit 4
printf '%s\n' "$version"
"""

_GUEST_INSTALLER = r"""\
set -eu
source=$1 digest=$2 version=$3 stage_name=$4 runtime_root=$5 binary=$6
case "$binary" in claude|claude.exe) ;; *) exit 2 ;; esac
suffix=${binary#claude}
case "$runtime_root" in /*) ;; *) exit 2 ;; esac
case "$runtime_root" in *[!A-Za-z0-9/_-]*|*/../*|*/..) exit 2 ;; esac
case "$version" in 2.1.321) ;; *) exit 2 ;; esac
case "$digest" in *[!0-9a-f]*|'') exit 2 ;; esac
[ "${#digest}" -eq 64 ] || exit 2
case "$stage_name" in .claude-stage-[0-9a-f]*) ;; *) exit 2 ;; esac
[ "${#stage_name}" -eq 46 ] || exit 2
stage=
cleanup() { [ -z "$stage" ] || rm -f "$stage"; rm -f "$source"; }
trap cleanup EXIT HUP INT TERM
mkdir -p "$runtime_root"
path=$runtime_root
while [ "$path" != / ]; do
    [ ! -L "$path" ] && [ -d "$path" ] || exit 3
    path=${path%/*}
    [ -n "$path" ] || path=/
done
root=$runtime_root/claude-agent
version_dir=$root/$version
for directory in "$root" "$version_dir"; do
    if [ -L "$directory" ]; then exit 3; fi
    if [ ! -e "$directory" ]; then mkdir "$directory"; chmod 755 "$directory"; fi
    [ -d "$directory" ] && [ ! -L "$directory" ] || exit 3
done
final=$version_dir/$binary
sha() { sha256sum "$1" | cut -d ' ' -f 1; }
valid() {
    [ -f "$1" ] && [ ! -L "$1" ] && [ "$(sha "$1")" = "$digest" ] || return 1
    output=$("$1" --version 2>/dev/null) || return 1
    [ "${output%% *}" = "$version" ]
}
if [ -e "$final" ] || [ -L "$final" ]; then
    valid "$final" || exit 4
    printf '%s\n' "$version"
    exit 0
fi
[ -f "$source" ] && [ ! -L "$source" ] && [ "$(sha "$source")" = "$digest" ] || exit 5
stage=$version_dir/$stage_name$suffix
( set -C; : > "$stage" ) || exit 6
cat "$source" > "$stage"
chmod 555 "$stage"
valid "$stage" || exit 7
if ! ln "$stage" "$final" 2>/dev/null; then
    valid "$final" || exit 8
fi
printf '%s\n' "$version"
"""


class ArtifactProvisionError(RuntimeError):
    """Raised when a pinned runtime artifact cannot be provisioned safely."""


class ArtifactRequestError(ValueError):
    """Raised for safe caller/platform validation errors."""


class RuntimeArtifactManager:
    """Ensure manifest-whitelisted native tools inside a guest workspace."""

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
                    instance_id, ["sh", "-c", _GUEST_PLATFORM_PROBE],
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

    async def _ensure_computer_use(self, workspace_id: uuid.UUID) -> dict[str, Any]:
        """Reuse the pinned cache, upload and fenced guest installer pipeline."""
        package = computer_use_artifact
        info = self._get_cached(workspace_id)
        if not getattr(info, "instance_id", None):
            raise ArtifactRequestError("Workspace has no active instance")
        instance_id = info.instance_id
        runtime = self._get_runtime(workspace_id)
        platform = await self._guest_platform(runtime, instance_id)
        if platform.startswith("win32-"):
            raise ArtifactRequestError("Computer Use requires a Linux workspace")
        spec = package.manifest_entry()["platforms"].get(platform)
        if spec is None:
            raise ArtifactRequestError("Computer Use requires Linux glibc x64 or arm64")
        async with self._locked(("computer-use", package.VERSION, platform)):
            cache = self._safe_cache_dirs(
                platform, spec["sha256"], "computer-use", package.VERSION
            )
            node = cache / "node.tar.xz"
            if (
                not node.exists()
                or node.stat().st_size != spec["size"]
                or await asyncio.to_thread(self._hash_file, node) != spec["sha256"]
            ):
                await self._download(spec["url"], spec["size"], spec["sha256"], node)
            bundle_spec = json.loads(
                package.ASSET.with_suffix("").with_suffix(".json").read_text()
            )
            if (
                package.ASSET.stat().st_size != bundle_spec["size"]
                or await asyncio.to_thread(self._hash_file, package.ASSET)
                != bundle_spec["sha256"]
            ):
                raise ArtifactProvisionError(
                    "Computer Use bundle integrity check failed"
                )
            hashes = await asyncio.to_thread(package.inspect_bundle, package.ASSET)

            def node_hash() -> str:
                with tarfile.open(node, "r:xz") as archive:
                    stream = archive.extractfile(package.node_member(archive, platform))
                    digest = hashlib.sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                    return digest.hexdigest()

            hashes["node"] = await asyncio.to_thread(node_hash)
            final = Path(self._guest_runtime_root) / "computer-use" / package.VERSION
            hashes["opencuria-cua"] = hashlib.sha256(
                package.launcher(final)
            ).hexdigest()
            token = uuid.uuid4().hex
            sources = [
                f"/tmp/opencuria-cua-{token}-{kind}" for kind in ("node", "bundle")
            ]

            def command(action: str) -> list[str]:
                return [
                    "/usr/bin/python3",
                    "-c",
                    Path(package.__file__).read_text(),
                    action,
                    self._guest_runtime_root,
                    *sources,
                    platform,
                    bundle_spec["sha256"],
                    json.dumps(hashes, sort_keys=True),
                ]

            # A complete verified installation needs no guest upload or package-manager work.
            code, output = await asyncio.wait_for(
                runtime.exec_command_wait(
                    instance_id, command("verify"), max_output=COMMAND_OUTPUT_LIMIT
                ),
                30,
            )
            if code != 0 or output.strip() != package.VERSION:

                def upload_archive() -> bytes:
                    buffer = io.BytesIO()
                    with tarfile.open(fileobj=buffer, mode="w") as archive:
                        for source, path in zip(sources, (node, package.ASSET)):
                            entry = tarfile.TarInfo(Path(source).name)
                            entry.size = path.stat().st_size
                            entry.mode = 0o600
                            with path.open("rb") as stream:
                                archive.addfile(entry, stream)
                    return buffer.getvalue()

                payload = await asyncio.to_thread(upload_archive)
                upload = asyncio.create_task(
                    asyncio.wait_for(
                        runtime.put_archive(instance_id, "/tmp", payload), 600
                    )
                )
                try:
                    await asyncio.shield(upload)
                    code, output = await self._complete_guest_operation(
                        runtime.exec_command_wait(
                            instance_id,
                            command("install"),
                            max_output=COMMAND_OUTPUT_LIMIT,
                        ),
                        timeout=660,
                    )
                    if code != 0 or output.strip() != package.VERSION:
                        raise ArtifactProvisionError("Computer Use provisioning failed")
                finally:

                    async def cleanup() -> None:
                        await asyncio.gather(
                            *(
                                self._settle_cancelled_upload(
                                    upload, runtime, instance_id, source
                                )
                                for source in sources
                            )
                        )

                    cleanup_task = asyncio.create_task(cleanup())
                    self._retain_background_task(cleanup_task)
                    await asyncio.shield(cleanup_task)
            if self._get_cached(workspace_id).instance_id != instance_id:
                raise ArtifactProvisionError(
                    "Workspace changed during artifact provisioning"
                )
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)
            code, output = await asyncio.wait_for(
                runtime.exec_command_wait(
                    instance_id, command("verify"), max_output=COMMAND_OUTPUT_LIMIT
                ),
                30,
            )
            if code != 0 or output.strip() != package.VERSION:
                raise ArtifactProvisionError("Computer Use runtime verification failed")
            return {
                "ok": True,
                "path": str(final / "opencuria-cua"),
                "version": package.VERSION,
                "platform": platform,
            }

    @live_interaction
    async def ensure_runtime_artifact(
        self,
        workspace_id: uuid.UUID,
        artifact_id: str,
        version: str,
    ) -> dict[str, Any]:
        """Provision one approved native artifact into a workspace atomically."""
        if not isinstance(workspace_id, uuid.UUID):
            raise ArtifactRequestError("workspace_id must be a UUID")
        if not isinstance(artifact_id, str) or not isinstance(version, str):
            raise ArtifactRequestError("Invalid artifact identity")
        if artifact_id == "computer-use":
            if version != computer_use_artifact.VERSION:
                raise ArtifactRequestError("Unapproved runtime artifact or version")
            return await self._ensure_computer_use(workspace_id)
        entry = self._manifest.get("artifacts", {}).get(artifact_id)
        if not entry or entry.get("version") != version:
            raise ArtifactRequestError("Unapproved runtime artifact or version")
        if (artifact_id, version) not in {
            ("claude-agent", "2.1.321"),
            ("codex-agent", "0.166.0"),
        }:
            raise ArtifactRequestError("Unapproved runtime artifact or version")
        platforms = entry.get("platforms")
        if not isinstance(platforms, dict):
            raise TypeError("Runtime artifact manifest is invalid")

        info = self._get_cached(workspace_id)
        if not getattr(info, "instance_id", None):
            raise ArtifactRequestError("Workspace has no active instance")
        instance_id = info.instance_id
        runtime = self._get_runtime(workspace_id)
        platform_key = await self._guest_platform(runtime, instance_id)
        spec = platforms.get(platform_key)
        if not isinstance(spec, dict):
            raise ArtifactRequestError("Unsupported workspace platform")
        digest = spec.get("sha256")
        url = spec.get("url")
        size = spec.get("size")
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
            or not isinstance(url, str)
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size <= 0
            or size > ARTIFACT_MAX_DOWNLOAD_SIZE
            or (
                artifact_id == "claude-agent"
                and (
                    CLAUDE_PLATFORM_PINS.get(platform_key) != (digest, size)
                    or url
                    != "https://downloads.claude.ai/claude-code-releases/2.1.321/"
                    f"{platform_key}/{claude_binary_name(platform_key)}"
                )
            )
            or (
                artifact_id == "codex-agent"
                and spec != codex_artifact.manifest_entry()["platforms"][platform_key]
            )
        ):
            raise RuntimeError("Runtime artifact manifest is invalid")
        key = (artifact_id, version, platform_key)
        async with self._locked(key):
            try:
                is_codex = artifact_id == "codex-agent"
                cache_dir = self._safe_cache_dirs(
                    platform_key, digest, artifact_id, version
                )
                binary = cache_dir / ("package.tar.gz" if is_codex else "claude")
                cached_size = binary.lstat().st_size if binary.exists() else -1
                if (
                    cached_size != size
                    or await asyncio.to_thread(self._hash_file, binary) != digest
                ):
                    try:
                        binary.unlink()
                    except FileNotFoundError:
                        pass
                    await self._download(url, size, digest, binary)
                if binary.stat().st_size != size:
                    raise ArtifactProvisionError("Artifact cache size mismatch")

                hashes = None
                if is_codex:
                    if await asyncio.to_thread(self._hash_file, binary) != digest:
                        raise ArtifactProvisionError("Artifact checksum mismatch")
                    hashes = await asyncio.to_thread(
                        codex_artifact.inspect_package,
                        binary,
                        codex_artifact.target_for_platform(platform_key),
                    )
                archive_name = f"opencuria-{artifact_id}-{digest}-{uuid.uuid4().hex}"
                archive = await asyncio.to_thread(
                    self._make_archive, binary, archive_name
                )
                source = f"/tmp/{archive_name}"
                upload = asyncio.create_task(
                    asyncio.wait_for(
                        runtime.put_archive(instance_id, "/tmp", archive),
                        timeout=600,
                    )
                )
                try:
                    await asyncio.shield(upload)
                except asyncio.CancelledError:
                    cleanup = asyncio.create_task(
                        self._settle_cancelled_upload(
                            upload, runtime, instance_id, source
                        )
                    )
                    self._retain_background_task(cleanup)
                    raise
                stage_name = ".claude-stage-" + uuid.uuid4().hex
                guest_runtime_root = self._guest_runtime_root
                claude_binary = claude_binary_name(platform_key)
                try:
                    install_command = [
                        "sh",
                        "-c",
                        _GUEST_INSTALLER,
                        "opencuria-artifact-installer",
                        source,
                        digest,
                        version,
                        stage_name,
                        guest_runtime_root,
                        claude_binary,
                    ]
                    if is_codex:
                        install_command = self._codex_guest_command(
                            "install", source, digest, platform_key, hashes
                        )
                    # A first launch of a large native binary can wait for an
                    # antivirus scan (Windows guests), so both share one bound.
                    code, output = await self._complete_guest_operation(
                        runtime.exec_command_wait(
                            instance_id,
                            install_command,
                            max_output=COMMAND_OUTPUT_LIMIT,
                        ),
                        timeout=180,
                    )
                    if code != 0 or output.strip() != version:
                        raise ArtifactProvisionError(
                            "Runtime artifact provisioning failed"
                        )
                except ArtifactProvisionError:
                    await self._cleanup_guest_archive(runtime, instance_id, source)
                    raise
                except Exception as exc:
                    await self._cleanup_guest_archive(runtime, instance_id, source)
                    raise ArtifactProvisionError(
                        "Runtime artifact provisioning failed"
                    ) from exc
                current = self._get_cached(workspace_id)
                if current.instance_id != instance_id:
                    raise ArtifactProvisionError(
                        "Workspace changed during artifact provisioning"
                    )
                if self.capture_fence is not None:
                    self.capture_fence.check_current(workspace_id)
                verify_command = [
                    "sh",
                    "-c",
                    _GUEST_VERIFY,
                    "opencuria-artifact-verify",
                    guest_runtime_root,
                    digest,
                    version,
                    claude_binary,
                ]
                if is_codex:
                    verify_command = self._codex_guest_command(
                        "verify", source, digest, platform_key, hashes
                    )
                try:
                    code, output = await asyncio.wait_for(
                        runtime.exec_command_wait(
                            instance_id,
                            verify_command,
                            max_output=COMMAND_OUTPUT_LIMIT,
                        ),
                        timeout=30,
                    )
                except Exception as exc:
                    # Verification is deliberately rerun after the install
                    # command and workspace-identity fence.
                    raise ArtifactProvisionError(
                        "Runtime artifact provisioning failed"
                    ) from exc
                if code != 0 or output.strip() != version:
                    raise ArtifactProvisionError("Runtime artifact provisioning failed")
                entrypoint = (
                    codex_artifact.target_spec(
                        codex_artifact.target_for_platform(platform_key)
                    ).entrypoint
                    if is_codex
                    else claude_binary
                )
                guest_path = (
                    f"{guest_runtime_root}/{artifact_id}/{version}/{entrypoint}"
                )
                return {
                    "ok": True,
                    "path": guest_path,
                    "version": version,
                    "platform": platform_key,
                }
            except (ArtifactRequestError, ArtifactProvisionError):
                raise
            except Exception as exc:
                logger.warning(
                    "runtime_artifact_ensure_failed",
                    workspace_id=str(workspace_id),
                    artifact_id=artifact_id,
                    version=version,
                    platform=platform_key,
                )
                raise ArtifactProvisionError(
                    "Runtime artifact provisioning failed"
                ) from exc


__all__ = ["ArtifactProvisionError", "RuntimeArtifactManager"]

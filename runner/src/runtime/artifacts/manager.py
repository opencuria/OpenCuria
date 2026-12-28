"""Ensure manifest-whitelisted native runtimes inside guest workspaces."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import tarfile
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeGuard

import structlog

from src.runtime.base import COMMAND_OUTPUT_LIMIT, RuntimeBackend
from src.runtime.fencing import live_interaction
from src.runtime.guest_paths import guest_temp_path
from src.runtime.json_values import is_dict

from . import codex_artifact, computer_use_artifact
from .spec import (
    ARTIFACT_MAX_DOWNLOAD_SIZE,
    CLAUDE_PLATFORM_PINS,
    CLAUDE_RELEASES,
    CLAUDE_VERSION,
    GUEST_EXIT_DAMAGED,
    GUEST_INSTALLER,
    GUEST_VERIFY,
    INVALID_INSTALLATION_REASONS,
    ArtifactDamagedError,
    ArtifactProvisionError,
    ArtifactRequestError,
    claude_binary_name,
)
from .transfer import ArtifactTransfers

logger = structlog.get_logger(__name__)

#: The native artifacts and versions the runner provisions besides Computer Use.
_NATIVE_ARTIFACTS = frozenset(
    {("claude-agent", CLAUDE_VERSION), ("codex-agent", codex_artifact.VERSION)}
)


@dataclass(frozen=True)
class _Target:
    """The workspace guest an artifact is provisioned into."""

    workspace_id: uuid.UUID
    instance_id: str
    runtime: RuntimeBackend
    platform: str


@dataclass(frozen=True)
class _Pin:
    """A pinned download of one native artifact for one platform."""

    artifact_id: str
    version: str
    url: str
    sha256: str
    size: int

    @property
    def is_codex(self) -> bool:
        """Whether this is the Codex app-server package (else Claude Code)."""
        return self.artifact_id == "codex-agent"


@dataclass(frozen=True)
class _GuestInstall:
    """An uploaded package's installer command and the files it may report."""

    #: Guest path of the uploaded package.
    source: str
    command: list[str]
    #: Package files the installer may name, mapped to their pinned hashes.
    expected: Mapping[str, str]


@dataclass(frozen=True)
class _ComputerUsePackage:
    """What the Computer Use guest installer verifies and installs."""

    platform: str
    bundle_digest: str
    hashes: dict[str, str]
    #: Guest paths of the uploaded Node archive and bundle.
    sources: tuple[str, str]

    def argv(self, action: str, runtime_root: str) -> list[str]:
        """Return the guest installer command for *action* (install, verify)."""
        return [
            "/usr/bin/python3",
            "-c",
            Path(computer_use_artifact.__file__).read_text(),
            action,
            runtime_root,
            *self.sources,
            self.platform,
            self.bundle_digest,
            json.dumps(self.hashes, sort_keys=True),
        ]


#: Seconds a guest has to check or to install an agent runtime: a busy workspace takes
#: long to read its up to 240 MB, and a first launch can wait for an antivirus scan
#: (Windows guests).
_NATIVE_COMMAND_LIMIT = 180

#: ``invalid <reason> <file> <found sha256>``; ``-`` names no file or hash.
_INVALID_REPORT = re.compile(r"invalid ([a-z_]+) ([A-Za-z0-9._/-]+) (-|[0-9a-f]{64})")


@dataclass(frozen=True)
class _SetAside:
    """An invalid installation a guest installer renamed aside."""

    reason: str
    #: The package file the reason concerns, if the installer named one.
    file: str | None
    expected_sha256: str | None
    found_sha256: str | None


def _installer_output(
    output: str, expected: Mapping[str, str]
) -> tuple[_SetAside | None, str]:
    """Split an installer's ``invalid`` report from the rest of its output.

    The report names a fixed reason, a package file of *expected* (file to
    pinned hash) or ``-``, and a SHA-256 or ``-``. Anything else is no report,
    so guest text never reaches a log field.
    """
    first, _, rest = output.partition("\n")
    report = _INVALID_REPORT.fullmatch(first)
    if report is None:
        return None, output.strip()
    reason, file, found = report.groups()
    if reason not in INVALID_INSTALLATION_REASONS or file not in {"-", *expected}:
        return None, output.strip()
    set_aside = _SetAside(
        reason,
        None if file == "-" else file,
        expected.get(file),
        None if found == "-" else found,
    )
    return set_aside, rest.strip()


def _is_sha256(value: object) -> TypeGuard[str]:
    """Whether *value* is a lowercase hex SHA-256 digest."""
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _is_download_size(value: object) -> TypeGuard[int]:
    """Whether *value* is a positive size within the download limit."""
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 < value <= ARTIFACT_MAX_DOWNLOAD_SIZE
    )


def _native_pin(
    artifact_id: str, version: str, spec: Mapping[object, object], platform: str
) -> _Pin:
    """Return the manifest's platform entry once it matches the pinned release."""
    digest, url, size = spec.get("sha256"), spec.get("url"), spec.get("size")
    if (
        not _is_sha256(digest)
        or not isinstance(url, str)
        or not _is_download_size(size)
    ):
        raise RuntimeError("Runtime artifact manifest is invalid")
    pin = _Pin(artifact_id, version, url, digest, size)
    if artifact_id == "claude-agent":
        pinned = CLAUDE_PLATFORM_PINS.get(platform) == (pin.sha256, pin.size)
        expected_url = f"{CLAUDE_RELEASES}{platform}/{claude_binary_name(platform)}"
        if not pinned or url != expected_url:
            raise RuntimeError("Runtime artifact manifest is invalid")
    elif spec != codex_artifact.manifest_entry()["platforms"][platform]:
        raise RuntimeError("Runtime artifact manifest is invalid")
    return pin


def _node_hash(node: Path, platform: str) -> str:
    """Hash the Node interpreter inside its official archive."""
    with tarfile.open(node, "r:xz") as archive:
        stream = archive.extractfile(
            computer_use_artifact.node_member(archive, platform)
        )
        if stream is None:
            raise ArtifactProvisionError("Invalid Node interpreter")
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


class RuntimeArtifactManager(ArtifactTransfers):
    """Ensure manifest-whitelisted native tools inside a guest workspace."""

    @staticmethod
    def _installed(
        target: _Target,
        artifact: tuple[str, str],
        result: tuple[int, str],
        expected: Mapping[str, str],
    ) -> bool:
        """Log what the installer replaced; return whether it confirmed *artifact*.

        A damaged runtime the installer could not replace raises
        :class:`ArtifactDamagedError`.
        """
        (artifact_id, version), (code, output) = artifact, result
        set_aside, rest = _installer_output(output, expected)
        fields: dict[str, str | None] = {
            "workspace_id": str(target.workspace_id),
            "artifact_id": artifact_id,
            "version": version,
            "platform": target.platform,
        }
        if set_aside is not None:
            fields.update(
                reason=set_aside.reason,
                file=set_aside.file,
                expected_sha256=set_aside.expected_sha256,
                found_sha256=set_aside.found_sha256,
            )
        if code == GUEST_EXIT_DAMAGED:
            logger.warning("runtime_artifact_replace_failed", **fields)
            raise ArtifactDamagedError
        installed = code == 0 and rest == version
        if installed and set_aside is not None:
            logger.warning("runtime_artifact_replaced", **fields)
        return installed

    async def _target(self, workspace_id: uuid.UUID) -> _Target:
        """Return the workspace's active guest and its platform."""
        info = self._get_cached(workspace_id)
        if not getattr(info, "instance_id", None):
            raise ArtifactRequestError("Workspace has no active instance")
        runtime = self._get_runtime(workspace_id)
        platform = await self._guest_platform(runtime, info.instance_id)
        return _Target(workspace_id, info.instance_id, runtime, platform)

    def _check_unchanged(self, target: _Target) -> None:
        """Refuse a workspace that was replaced or captured meanwhile."""
        if self._get_cached(target.workspace_id).instance_id != target.instance_id:
            raise ArtifactProvisionError(
                "Workspace changed during artifact provisioning"
            )
        if self.capture_fence is not None:
            self.capture_fence.check_current(target.workspace_id)

    async def _guest_command(
        self, target: _Target, command: list[str], timeout: float
    ) -> tuple[int, str]:
        """Run a guest command whose output is a version or nothing."""
        return await asyncio.wait_for(
            target.runtime.exec_command_wait(
                target.instance_id, command, max_output=COMMAND_OUTPUT_LIMIT
            ),
            timeout,
        )

    async def _settled_guest_command(
        self, target: _Target, command: list[str], timeout: float
    ) -> tuple[int, str]:
        """Run a guest command with side effects; cancellation lets it settle."""
        return await self._complete_guest_operation(
            target.runtime.exec_command_wait(
                target.instance_id, command, max_output=COMMAND_OUTPUT_LIMIT
            ),
            timeout=timeout,
        )

    async def _cached_node(
        self, platform: str, spec: computer_use_artifact.PlatformPackage
    ) -> Path:
        """Return the verified official Node archive, downloading it if needed."""
        package = computer_use_artifact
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
        return node

    async def _bundle_digest(self) -> str:
        """Return the shipped Computer Use bundle's digest once it is intact."""
        asset = computer_use_artifact.ASSET
        bundle_spec = json.loads(asset.with_suffix("").with_suffix(".json").read_text())
        if (
            asset.stat().st_size != bundle_spec["size"]
            or await asyncio.to_thread(self._hash_file, asset) != bundle_spec["sha256"]
        ):
            raise ArtifactProvisionError("Computer Use bundle integrity check failed")
        return bundle_spec["sha256"]

    async def _node_digest(
        self, platform: str, spec: computer_use_artifact.PlatformPackage
    ) -> str:
        """Return the interpreter's hash; its pinned archive is unpacked once."""
        hashes = self._package_hashes.get(spec["sha256"])
        if hashes is None:
            node = await self._cached_node(platform, spec)
            hashes = {"node": await asyncio.to_thread(_node_hash, node, platform)}
            self._package_hashes[spec["sha256"]] = hashes
        return hashes["node"]

    async def _computer_use_package(
        self,
        platform: str,
        spec: computer_use_artifact.PlatformPackage,
        final: Path,
    ) -> _ComputerUsePackage:
        """Hash every file the guest must end up with; name unique uploads."""
        package = computer_use_artifact
        bundle_digest = await self._bundle_digest()
        hashes = await asyncio.to_thread(package.inspect_bundle, package.ASSET)
        hashes["node"] = await self._node_digest(platform, spec)
        hashes["opencuria-cua"] = hashlib.sha256(package.launcher(final)).hexdigest()
        token = uuid.uuid4().hex
        sources = (
            guest_temp_path(f"opencuria-cua-{token}-node"),
            guest_temp_path(f"opencuria-cua-{token}-bundle"),
        )
        return _ComputerUsePackage(platform, bundle_digest, hashes, sources)

    async def _computer_use_verified(
        self, target: _Target, package: _ComputerUsePackage
    ) -> bool:
        """Whether the guest holds the complete verified installation."""
        code, output = await self._guest_command(
            target, package.argv("verify", self._guest_runtime_root), 30
        )
        return code == 0 and output.strip() == computer_use_artifact.VERSION

    async def _install_computer_use(
        self, target: _Target, node: Path, package: _ComputerUsePackage
    ) -> None:
        """Upload Node and the bundle, run the installer, then drop the uploads."""
        files = {
            Path(package.sources[0]).name: node,
            Path(package.sources[1]).name: computer_use_artifact.ASSET,
        }
        upload = asyncio.create_task(
            self._put_files(target.runtime, target.instance_id, files)
        )
        try:
            await asyncio.shield(upload)
            result = await self._settled_guest_command(
                target, package.argv("install", self._guest_runtime_root), 660
            )
            artifact = ("computer-use", computer_use_artifact.VERSION)
            if not self._installed(target, artifact, result, package.hashes):
                raise ArtifactProvisionError("Computer Use provisioning failed")
        finally:

            async def cleanup() -> None:
                await asyncio.gather(
                    *(
                        self._settle_cancelled_upload(
                            upload, target.runtime, target.instance_id, source
                        )
                        for source in package.sources
                    )
                )

            cleanup_task = asyncio.create_task(cleanup())
            self._retain_background_task(cleanup_task)
            await asyncio.shield(cleanup_task)

    async def _ensure_computer_use(self, workspace_id: uuid.UUID) -> dict[str, Any]:
        """Reuse the pinned cache, upload and fenced guest installer pipeline."""
        version = computer_use_artifact.VERSION
        target = await self._target(workspace_id)
        if target.platform.startswith("win32-"):
            raise ArtifactRequestError("Computer Use requires a Linux workspace")
        spec = computer_use_artifact.manifest_entry()["platforms"].get(target.platform)
        if spec is None:
            raise ArtifactRequestError("Computer Use requires Linux glibc x64 or arm64")
        cache = ("computer-use", version, target.platform)
        async with self._provisioning(workspace_id, "computer-use"):
            final = Path(self._guest_runtime_root) / "computer-use" / version
            async with self._locked(cache):
                package = await self._computer_use_package(target.platform, spec, final)
            # A complete verified installation needs no guest upload or
            # package-manager work.
            if await self._computer_use_verified(target, package):
                self._check_unchanged(target)
            else:
                async with self._locked(cache):
                    node = await self._cached_node(target.platform, spec)
                await self._install_computer_use(target, node, package)
                self._check_unchanged(target)
                if not await self._computer_use_verified(target, package):
                    raise ArtifactProvisionError(
                        "Computer Use runtime verification failed"
                    )
            return {
                "ok": True,
                "path": str(final / "opencuria-cua"),
                "version": version,
                "platform": target.platform,
            }

    def _approved_platforms(
        self, artifact_id: str, version: str
    ) -> dict[object, object]:
        """Return the manifest platforms of an approved native artifact."""
        entry = self._manifest.get("artifacts", {}).get(artifact_id)
        if not entry or entry.get("version") != version:
            raise ArtifactRequestError("Unapproved runtime artifact or version")
        if (artifact_id, version) not in _NATIVE_ARTIFACTS:
            raise ArtifactRequestError("Unapproved runtime artifact or version")
        platforms = entry.get("platforms")
        if not is_dict(platforms):
            raise TypeError("Runtime artifact manifest is invalid")
        return platforms

    @live_interaction
    async def ensure_runtime_artifact(
        self,
        workspace_id: uuid.UUID,
        artifact_id: str,
        version: str,
    ) -> dict[str, Any]:
        """Provision one approved native artifact into a workspace atomically."""
        if artifact_id == "computer-use":
            if version != computer_use_artifact.VERSION:
                raise ArtifactRequestError("Unapproved runtime artifact or version")
            return await self._ensure_computer_use(workspace_id)
        platforms = self._approved_platforms(artifact_id, version)
        target = await self._target(workspace_id)
        spec = platforms.get(target.platform)
        if not is_dict(spec):
            raise ArtifactRequestError("Unsupported workspace platform")
        pin = _native_pin(artifact_id, version, spec, target.platform)
        async with self._provisioning(workspace_id, artifact_id):
            try:
                return await self._provision_native(target, pin)
            except (ArtifactRequestError, ArtifactProvisionError):
                raise
            except Exception as exc:
                logger.warning(
                    "runtime_artifact_ensure_failed",
                    workspace_id=str(workspace_id),
                    artifact_id=artifact_id,
                    version=version,
                    platform=target.platform,
                )
                raise ArtifactProvisionError(
                    "Runtime artifact provisioning failed"
                ) from exc

    async def _cached_native(self, target: _Target, pin: _Pin) -> Path:
        """Return the verified cached download, fetching it when missing."""
        cache_dir = self._safe_cache_dirs(
            target.platform, pin.sha256, pin.artifact_id, pin.version
        )
        binary = cache_dir / ("package.tar.gz" if pin.is_codex else "claude")
        cached_size = binary.lstat().st_size if binary.exists() else -1
        if (
            cached_size != pin.size
            or await asyncio.to_thread(self._hash_file, binary) != pin.sha256
        ):
            with contextlib.suppress(FileNotFoundError):
                binary.unlink()
            await self._download(pin.url, pin.size, pin.sha256, binary)
        if binary.stat().st_size != pin.size:
            raise ArtifactProvisionError("Artifact cache size mismatch")
        return binary

    async def _codex_hashes(self, target: _Target, pin: _Pin) -> dict[str, str]:
        """Return the hash of every file in the pinned Codex package.

        The package is unpacked once; its digest fixes the result.
        """
        hashes = self._package_hashes.get(pin.sha256)
        if hashes is None:
            package = await self._cached_native(target, pin)
            hashes = await asyncio.to_thread(
                codex_artifact.inspect_package,
                package,
                codex_artifact.target_for_platform(target.platform),
            )
            self._package_hashes[pin.sha256] = hashes
        return hashes

    async def _upload_native(self, target: _Target, pin: _Pin, binary: Path) -> str:
        """Upload the cached download under a unique guest name; return it."""
        archive_name = f"opencuria-{pin.artifact_id}-{pin.sha256}-{uuid.uuid4().hex}"
        source = guest_temp_path(archive_name)
        upload = asyncio.create_task(
            self._put_files(target.runtime, target.instance_id, {archive_name: binary})
        )
        try:
            await asyncio.shield(upload)
        except asyncio.CancelledError:
            cleanup = asyncio.create_task(
                self._settle_cancelled_upload(
                    upload, target.runtime, target.instance_id, source
                )
            )
            self._retain_background_task(cleanup)
            raise
        return source

    def _native_command(
        self, action: str, target: _Target, pin: _Pin, source: str
    ) -> list[str]:
        """Return the guest command that installs or verifies a native artifact."""
        claude_binary = claude_binary_name(target.platform)
        if action == "install":
            return [
                "sh",
                "-c",
                GUEST_INSTALLER,
                "opencuria-artifact-installer",
                source,
                pin.sha256,
                pin.version,
                ".claude-stage-" + uuid.uuid4().hex,
                self._guest_runtime_root,
                claude_binary,
            ]
        return [
            "sh",
            "-c",
            GUEST_VERIFY,
            "opencuria-artifact-verify",
            self._guest_runtime_root,
            pin.sha256,
            pin.version,
            claude_binary,
        ]

    async def _install_native(
        self, target: _Target, pin: _Pin, install: _GuestInstall
    ) -> None:
        """Run the installer; remove the upload when it fails."""
        try:
            result = await self._settled_guest_command(
                target, install.command, _NATIVE_COMMAND_LIMIT
            )
            if not self._installed(
                target, (pin.artifact_id, pin.version), result, install.expected
            ):
                raise ArtifactProvisionError("Runtime artifact provisioning failed")
        except ArtifactProvisionError:
            await self._cleanup_guest_archive(
                target.runtime, target.instance_id, install.source
            )
            raise
        except Exception as exc:
            await self._cleanup_guest_archive(
                target.runtime, target.instance_id, install.source
            )
            raise ArtifactProvisionError(
                "Runtime artifact provisioning failed"
            ) from exc

    async def _provision_native(self, target: _Target, pin: _Pin) -> dict[str, Any]:
        """Keep a verified installation, else cache, upload, install and reverify."""
        cache = (pin.artifact_id, pin.version, target.platform)
        hashes: dict[str, str] = {}
        if pin.is_codex:
            async with self._locked(cache):
                hashes = await self._codex_hashes(target, pin)

        def command(action: str, source: str) -> list[str]:
            if pin.is_codex:
                return self._codex_guest_command(
                    action, source, pin.sha256, target.platform, hashes
                )
            return self._native_command(action, target, pin, source)

        async def verified() -> bool:
            result = await self._guest_command(
                target, command("verify", "-"), _NATIVE_COMMAND_LIMIT
            )
            return result[0] == 0 and result[1].strip() == pin.version

        # A check that takes too long fails: it does not say that the runtime is missing,
        # and an upload would keep a guest that is too busy for it even busier.
        if await verified():
            self._check_unchanged(target)
            return self._native_result(target, pin)
        async with self._locked(cache):
            binary = await self._cached_native(target, pin)
        source = await self._upload_native(target, pin, binary)
        expected = hashes or {claude_binary_name(target.platform): pin.sha256}
        await self._install_native(
            target, pin, _GuestInstall(source, command("install", source), expected)
        )
        self._check_unchanged(target)
        # Verification is deliberately rerun after the install command and
        # the workspace-identity fence.
        if not await verified():
            raise ArtifactProvisionError("Runtime artifact provisioning failed")
        return self._native_result(target, pin)

    def _native_result(self, target: _Target, pin: _Pin) -> dict[str, Any]:
        """Describe the installed native artifact to the backend."""
        entrypoint = (
            codex_artifact.target_spec(
                codex_artifact.target_for_platform(target.platform)
            ).entrypoint
            if pin.is_codex
            else claude_binary_name(target.platform)
        )
        return {
            "ok": True,
            "path": f"{self._guest_runtime_root}/{pin.artifact_id}/{pin.version}/"
            f"{entrypoint}",
            "version": pin.version,
            "platform": target.platform,
        }

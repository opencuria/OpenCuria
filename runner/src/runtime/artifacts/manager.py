"""Ensure manifest-whitelisted native runtimes inside guest workspaces."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tarfile
import uuid
from pathlib import Path
from typing import Any

import structlog

from src.runtime.base import COMMAND_OUTPUT_LIMIT
from src.services.capture_fence import live_interaction

from . import codex_artifact, computer_use_artifact
from .spec import (
    ARTIFACT_MAX_DOWNLOAD_SIZE,
    CLAUDE_PLATFORM_PINS,
    GUEST_INSTALLER,
    GUEST_VERIFY,
    ArtifactProvisionError,
    ArtifactRequestError,
    claude_binary_name,
)
from .transfer import ArtifactTransfers

logger = structlog.get_logger(__name__)


class RuntimeArtifactManager(ArtifactTransfers):
    """Ensure manifest-whitelisted native tools inside a guest workspace."""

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

            # A complete verified installation needs no guest upload or
            # package-manager work.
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
                        GUEST_INSTALLER,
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
                    GUEST_VERIFY,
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

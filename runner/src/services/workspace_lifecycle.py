"""Workspace lifecycle orchestration across runtime and session managers.

The lifecycle owns workspace transitions and coordinates the injected
runtime, credential, background, stream, and desktop managers, plus harness
execution. Checkpoint and scrub-proof hooks connect lifecycle transitions to the
websocket's durable workspace state.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import wraps
from typing import Concatenate, ParamSpec, Protocol, TypeVar, runtime_checkable

import structlog
from structlog.typing import FilteringBoundLogger

from src.models import (
    QemuResources,
    WorkspaceCreation,
    WorkspaceCredentials,
    WorkspaceInfo,
)
from src.runtime.base import RuntimeBackend, WorkspaceConfig
from src.runtime.diagnostics import (
    CREDENTIAL_SCRUB_UNVERIFIED,
    IMAGE_UNAVAILABLE,
    INVALID_RESOURCES,
    OperationRejectedError,
)

from .capture_fence import CaptureFence
from .credentials import CredentialManager
from .operation_journal import CheckpointHook, ScrubProofHook
from .sessions.desktop.process import WorkspaceEndedEvidence
from .workspace_helpers import redact_credentials
from .workspace_registry import WorkspaceRegistry

logger = structlog.get_logger(__name__)

#: Tail of a failed clone's output kept in the runner log, after redaction.
_CLONE_LOG_CHARS = 4096

_P = ParamSpec("_P")
_T = TypeVar("_T")


class HarnessCommand(Protocol):
    """Harness command execution as the lifecycle drives it."""

    async def __call__(
        self, workspace_id: uuid.UUID, command: list[str], *, timeout: float
    ) -> tuple[int, str, str]:
        """Run argv in a workspace: exit code, stdout, stderr.

        Waiting longer than *timeout* raises ``asyncio.TimeoutError``.
        """
        ...


class BackgroundOwner(Protocol):
    """The background-process manager as the lifecycle drives it."""

    async def kill_all_background_processes(
        self, workspace_id: uuid.UUID, *, reason: str
    ) -> None:
        """End every tracked process of a workspace."""
        ...

    async def drop_background_tracking(
        self, workspace_id: uuid.UUID, *, reason: str
    ) -> int:
        """Forget tracked processes after a reboot; return how many."""
        ...


class StreamOwner(Protocol):
    """The stream manager as the lifecycle drives it."""

    async def close_workspace_streams(
        self, workspace_id: uuid.UUID, *, reason: str
    ) -> object:
        """Close the managed streams of a workspace."""
        ...

    async def confirm_workspace_ended(
        self, workspace_id: uuid.UUID, instance_id: str
    ) -> bool:
        """Confirm that the workspace's managed streams were disposed."""
        ...


class DesktopOwner(Protocol):
    """The desktop manager as the lifecycle drives it."""

    async def release_workspace(self, workspace_id: uuid.UUID) -> object:
        """Release the desktop leases of a workspace."""
        ...

    async def workspace_ended(
        self,
        workspace_id: uuid.UUID,
        instance_id: str,
        evidence: WorkspaceEndedEvidence,
    ) -> None:
        """Finish desktop ownership after the workspace ended."""
        ...


@runtime_checkable
class RemovalVerifier(Protocol):
    """A runtime that proves the exact absence of a removed workspace."""

    async def workspace_removed(self, instance_id: str) -> bool:
        """Whether every resource of the workspace is gone."""
        ...


@dataclass(frozen=True)
class LifecycleServices:
    """The managers a lifecycle transition coordinates."""

    credentials: CredentialManager
    exec_harness_command: HarnessCommand
    background: BackgroundOwner
    streams: StreamOwner
    desktop: DesktopOwner


def coordinated(
    method: Callable[Concatenate[WorkspaceLifecycle, uuid.UUID, _P], Awaitable[_T]],
) -> Callable[Concatenate[WorkspaceLifecycle, uuid.UUID, _P], Awaitable[_T]]:
    """Fence awaited lifecycle effects against stale registry observations.

    The operation holds the lifecycle lock, and its fenced calls reuse its
    admission only from its own task. Await them directly: before Python 3.12,
    ``asyncio.wait_for`` runs its awaitable in a new task, which waits for that
    lock until the operation gives up.
    """

    @wraps(method)
    async def wrapped(
        self: WorkspaceLifecycle,
        workspace_id: uuid.UUID,
        /,
        *args: _P.args,
        **kwargs: _P.kwargs,
    ) -> _T:
        fence = self.capture_fence
        if fence is not None:
            fence.check_available(workspace_id)
        async with self.registry.lifecycle(workspace_id):
            if fence is None:
                return await method(self, workspace_id, *args, **kwargs)
            async with fence.interaction(workspace_id, coordinated=True):
                return await method(self, workspace_id, *args, **kwargs)

    return wrapped


def _resource_settings(resources: QemuResources) -> dict[str, int]:
    """Return explicit resource settings for a reconfigure; all must be set."""
    if (
        resources.vcpus is None
        or resources.memory_mb is None
        or resources.disk_size_gb is None
    ):
        raise OperationRejectedError(
            INVALID_RESOURCES, "Missing QEMU resource settings for resume"
        )
    return {
        "qemu_vcpus": resources.vcpus,
        "qemu_memory_mb": resources.memory_mb,
        "qemu_disk_size_gb": resources.disk_size_gb,
    }


class WorkspaceLifecycle:
    """Sole orchestrator of workspace lifecycle transitions.

    Dependencies are the registry, runtime, and canonical managers
    used to carry out each lifecycle transition.
    """

    def __init__(
        self,
        registry: WorkspaceRegistry,
        runtime: RuntimeBackend,
        services: LifecycleServices,
        *,
        repo_clone_timeout: float = 1800,
    ) -> None:
        self.capture_fence: CaptureFence | None = None
        self.checkpoint_hook: CheckpointHook | None = None
        self.scrub_proof_hook: ScrubProofHook | None = None
        self.partial_workspace_identity: (
            Callable[[uuid.UUID], Awaitable[str | None]] | None
        ) = None
        self.registry = registry
        self._runtime = runtime
        self._credentials = services.credentials
        self._exec_harness_command = services.exec_harness_command
        self._background = services.background
        self._streams = services.streams
        self._desktop = services.desktop
        self._repo_clone_timeout = repo_clone_timeout

    async def _checkpoint(
        self, workspace_id: uuid.UUID, event: str, *, credentials_present: bool | None
    ) -> None:
        """Persist lifecycle evidence when the journal is attached."""
        if self.checkpoint_hook is not None:
            await self.checkpoint_hook(
                workspace_id, event, credentials_present=credentials_present
            )

    async def _confirm_workspace_ended(
        self, info: WorkspaceInfo, operation: str
    ) -> None:
        """Publish successful physical disposal before registry metadata disappears."""
        evidence = WorkspaceEndedEvidence(
            info.workspace_id, info.instance_id, operation
        )
        result = await self._streams.confirm_workspace_ended(
            info.workspace_id, info.instance_id
        )
        if result is not True:
            raise RuntimeError("Managed stream physical disposal confirmation failed")
        await self._desktop.workspace_ended(
            info.workspace_id, info.instance_id, evidence
        )

    async def _close_managed_before_end(
        self, workspace_id: uuid.UUID, reason: str
    ) -> None:
        """Attempt graceful owner closure; physical disposal is the final proof."""
        await self._preclose(
            lambda: self._streams.close_workspace_streams(workspace_id, reason=reason),
            workspace_id,
            reason,
        )
        await self._preclose(
            lambda: self._desktop.release_workspace(workspace_id), workspace_id, reason
        )

    @staticmethod
    async def _preclose(
        closing: Callable[[], Awaitable[object]], workspace_id: uuid.UUID, reason: str
    ) -> None:
        """Run one graceful closure; any failure is logged, not raised."""
        try:
            await closing()
        except Exception:
            logger.exception(
                "workspace_owner_preclose_unverified",
                workspace_id=str(workspace_id),
                reason=reason,
            )

    async def _inject_with_checkpoint(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        credentials: WorkspaceCredentials,
        log: FilteringBoundLogger,
    ) -> bool:
        """Checkpoint credential injection, then use the credential manager."""
        if self.checkpoint_hook is not None:
            workspace_id = next(
                (
                    key
                    for key, info in self.registry.cached_workspaces().items()
                    if info.instance_id == instance_id
                ),
                None,
            )
            if workspace_id is not None:
                await self.checkpoint_hook(
                    workspace_id, "injecting", credentials_present=None
                )
        return await self._credentials.inject_workspace_credentials(
            runtime, instance_id, credentials, log
        )

    # -- lifecycle ---------------------------------------------------------

    async def _clone_repo(
        self, workspace_id: uuid.UUID, repo_url: str, log: FilteringBoundLogger
    ) -> None:
        """Clone one repository; a failed clone is logged, not raised."""
        repo_label = redact_credentials(repo_url)
        log.info("cloning_repo", repo=repo_label)
        # Bound the guest process itself: cancelling SSH only abandons the
        # wait and cannot prove that git stopped writing to the disk. The
        # harness bounds the wait in this task (see ``coordinated``).
        try:
            exit_code, stdout, stderr = await self._exec_harness_command(
                workspace_id,
                [
                    "timeout",
                    "--kill-after=10s",
                    f"{self._repo_clone_timeout:g}s",
                    "env",
                    "GIT_TERMINAL_PROMPT=0",
                    "git",
                    "clone",
                    "--",
                    repo_url,
                ],
                timeout=self._repo_clone_timeout + 15,
            )
        except asyncio.TimeoutError as exc:
            raise RuntimeError(
                "Repository clone did not return after its execution limit"
            ) from exc
        if exit_code != 0:
            log.warning(
                "repo_clone_failed",
                repo=repo_label,
                exit_code=exit_code,
                output=redact_credentials((stdout + stderr)[-_CLONE_LOG_CHARS:]),
            )
        else:
            log.info("repo_cloned", repo=repo_label)

    async def _allocate(self, workspace_id: uuid.UUID, config: WorkspaceConfig) -> str:
        """Create the runtime workspace behind a ``creating`` reservation.

        The reservation precedes ``runtime.create_workspace()`` so heartbeat
        syncs during VM boot (60 s+ for QEMU) do not drop the workspace and
        make the backend mark it failed; its instance id is set afterwards.
        """
        reservation = WorkspaceInfo(
            workspace_id=workspace_id,
            instance_id="",
            status="creating",
        )
        self.registry.register_new_workspace(reservation)
        try:
            instance_id = await self._runtime.create_workspace(config)
        except OperationRejectedError:
            # Refused before allocation: nothing remains to reconcile or remove.
            self.registry.discard_reservation(reservation)
            raise
        except Exception:
            logger.exception(
                "workspace_creation_failed", workspace_id=str(workspace_id)
            )
            # A thrown error need not mean runtime creation had no effects.
            # Keep the incomplete entry for reconciliation and safe retry/removal.
            self.registry.get_cached(workspace_id).credentials_present = None
            raise
        # Update cache with the real instance_id now that the runtime has assigned it.
        self.registry.get_cached(workspace_id).instance_id = instance_id
        return instance_id

    @coordinated
    async def create_workspace(
        self, workspace_id: uuid.UUID, request: WorkspaceCreation
    ) -> tuple[uuid.UUID, bool]:
        """Create a new workspace, inject credentials, and clone repos.

        The credentials persist in the workspace until a controlled stop.
        Returns the workspace UUID and whether credentials were injected.
        """
        log = logger.bind(workspace_id=str(workspace_id))
        log.info(
            "creating_workspace",
            repos=[redact_credentials(r) for r in request.repos],
        )
        if not request.base_image_path:
            raise OperationRejectedError(
                IMAGE_UNAVAILABLE, "QEMU workspace creation requires a base image path"
            )
        setup = request.setup
        resources = setup.resources
        instance_id = await self._allocate(
            workspace_id,
            WorkspaceConfig(
                workspace_id=str(workspace_id),
                image=request.base_image_path,
                qemu_vcpus=resources.vcpus,
                qemu_memory_mb=resources.memory_mb,
                qemu_disk_size_gb=resources.disk_size_gb,
                guest_os=setup.guest_os,
            ),
        )
        credentials_present = await self._inject_with_checkpoint(
            self._runtime, instance_id, setup.credentials, log
        )
        for repo_url in request.repos:
            await self._clone_repo(workspace_id, repo_url, log)
        info = self.registry.get_cached(workspace_id)
        info.status = "running"
        info.credentials_present = credentials_present
        await self._checkpoint(
            workspace_id, "workspace:created", credentials_present=credentials_present
        )
        log.info("workspace_ready", credentials_present=credentials_present)
        return workspace_id, credentials_present

    async def _require_scrub_proof(
        self, workspace_id: uuid.UUID, info: WorkspaceInfo
    ) -> bool:
        """Accept a stopped guest only with an exact scrub proof."""
        if self.scrub_proof_hook is not None and await self.scrub_proof_hook(
            workspace_id
        ):
            info.credentials_present = False
            return False
        raise OperationRejectedError(
            CREDENTIAL_SCRUB_UNVERIFIED,
            "Stopped guest has no exact scrub proof; "
            "resume and stop to verify credential removal",
        )

    @coordinated
    async def stop_workspace(self, workspace_id: uuid.UUID) -> bool:
        """Remove credentials then stop a running workspace.

        Returns False because credentials are stripped before the instance
        is stopped. Raises if credential removal fails so the workspace
        stays running with secrets still present.
        """
        log = logger.bind(workspace_id=str(workspace_id))
        info = self.registry.get_cached(workspace_id)
        runtime = self.registry.get_runtime(workspace_id)

        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
        # Security decisions require a live observation, not heartbeat cache.
        status = await runtime.get_workspace_status(info.instance_id)
        info.status = status.status
        if info.status in {"exited", "stopped"}:
            return await self._require_scrub_proof(workspace_id, info)
        if info.status != "running":
            raise RuntimeError("Workspace live status is unknown or not running")

        info.credentials_present = None
        await self._checkpoint(workspace_id, "scrubbing", credentials_present=None)
        await self._credentials.remove_workspace_credentials(
            runtime, info.instance_id, log
        )
        await self._background.kill_all_background_processes(
            workspace_id, reason="stop"
        )
        await self._close_managed_before_end(workspace_id, "stop")
        await runtime.stop_workspace(info.instance_id)
        await self._confirm_workspace_ended(info, "stop")
        info.status = "exited"
        info.credentials_present = False
        await self._checkpoint(workspace_id, "scrubbed", credentials_present=False)
        log.info("workspace_stopped")
        return False

    @coordinated
    async def resume_workspace(
        self,
        workspace_id: uuid.UUID,
        resources: QemuResources,
        credentials: WorkspaceCredentials,
    ) -> bool:
        """Resume a stopped workspace and re-inject persistent credentials.

        Refusals precede every effect, including revoking the scrub proof, so a
        rejected resume leaves the stopped workspace exactly as it was.
        """
        log = logger.bind(workspace_id=str(workspace_id))
        info = self.registry.get_cached(workspace_id)
        runtime = self.registry.get_runtime(workspace_id)

        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
        settings = _resource_settings(resources)
        await runtime.validate_reconfigure(info.instance_id, **settings)

        info.credentials_present = None
        await self._checkpoint(workspace_id, "injecting", credentials_present=None)
        await runtime.reconfigure_workspace(info.instance_id, **settings, restart=False)

        await runtime.start_workspace(info.instance_id)
        info.status = "running"
        info.credentials_present = None
        credentials_present = await self._inject_with_checkpoint(
            runtime, info.instance_id, credentials, log
        )
        log.info("workspace_resumed", credentials_present=credentials_present)
        info.credentials_present = credentials_present
        await self._checkpoint(
            workspace_id, "workspace:resumed", credentials_present=credentials_present
        )
        return credentials_present

    @coordinated
    async def inject_credentials(
        self, workspace_id: uuid.UUID, credentials: WorkspaceCredentials
    ) -> bool:
        """Replace persistent credentials on a running workspace."""
        log = logger.bind(workspace_id=str(workspace_id))
        info = self.registry.get_cached(workspace_id)
        runtime = self.registry.get_runtime(workspace_id)
        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
        info.credentials_present = None
        credentials_present = await self._inject_with_checkpoint(
            runtime, info.instance_id, credentials, log
        )
        info.credentials_present = credentials_present
        await self._checkpoint(
            workspace_id,
            "workspace:credentials_injected",
            credentials_present=credentials_present,
        )
        return credentials_present

    @coordinated
    async def update_workspace_resources(
        self,
        workspace_id: uuid.UUID,
        *,
        qemu_vcpus: int,
        qemu_memory_mb: int,
        qemu_disk_size_gb: int,
    ) -> None:
        """Reconfigure resources for an existing QEMU workspace."""
        info = self.registry.get_cached(workspace_id)
        runtime = self.registry.get_runtime(workspace_id)
        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
        resources = {
            "qemu_vcpus": qemu_vcpus,
            "qemu_memory_mb": qemu_memory_mb,
            "qemu_disk_size_gb": qemu_disk_size_gb,
        }
        await runtime.validate_reconfigure(info.instance_id, **resources)
        # Reconfigure restarts the VM: all in-workspace stream processes
        # die with it, so close the tracked sessions first.
        await self._streams.close_workspace_streams(
            workspace_id, reason="reconfigure_resources"
        )
        await runtime.reconfigure_workspace(info.instance_id, **resources, restart=True)
        # The VM rebooted: every RAM process is dead, so drop tracking.
        # Keeping entries would report stale exited rows and risk
        # signalling a reused foreign PID after the reboot.
        await self._background.drop_background_tracking(
            workspace_id, reason="reconfigure_resources"
        )
        info.status = "running"

    async def _registry_identity(self, workspace_id: uuid.UUID) -> WorkspaceInfo | None:
        """Return the cached workspace, recovering a partial allocation's id."""
        info = self.registry.find_cached(workspace_id)
        if (info is not None and info.instance_id) or not (
            self.partial_workspace_identity
        ):
            return info
        instance_id = await self.partial_workspace_identity(workspace_id)
        if instance_id is None:
            return info
        if info is None:
            info = WorkspaceInfo(workspace_id, instance_id, "creating")
            self.registry.register_new_workspace(info)
        else:
            info.instance_id = instance_id
        return info

    async def _remove_without_identity(
        self, workspace_id: uuid.UUID, info: WorkspaceInfo | None
    ) -> None:
        """Finish removal of a workspace the runtime proves fully absent.

        QEMU can prove the exact canonical allocation is fully absent,
        including files and network. Domain absence alone is insufficient.
        """
        instance_id = str(workspace_id)
        runtime = self._runtime
        if not isinstance(
            runtime, RemovalVerifier
        ) or not await runtime.workspace_removed(instance_id):
            raise RuntimeError(
                "Managed workspace removal requires physical registry identity"
            )
        if info is None:
            info = WorkspaceInfo(workspace_id, instance_id, "removed")
            self.registry.register_new_workspace(info)
        else:
            info.instance_id = instance_id
            info.status = "removed"
        await self._confirm_workspace_ended(info, "remove")
        self.registry.evict(workspace_id)

    @coordinated
    async def remove_workspace(self, workspace_id: uuid.UUID) -> None:
        """Remove the exact guest before finalizing durable owners and cache state."""
        info = await self._registry_identity(workspace_id)
        if info is None or not info.instance_id:
            await self._remove_without_identity(workspace_id, info)
            return
        await self._background.kill_all_background_processes(
            workspace_id, reason="remove"
        )
        await self._close_managed_before_end(workspace_id, "remove")
        # Lifecycle's coordinated workspace lock fences replacement/start. Never
        # publish successful death on exceptions, or remove cache before confirmation.
        await self._runtime.remove_workspace(info.instance_id)
        await self._confirm_workspace_ended(info, "remove")
        self.registry.evict(workspace_id)

"""Image builds, image instances and image-backed workspace operations.

:class:`ImageManager` uses injected runtime, workspace lookup/store, and
credential dependencies; image-backed workspace updates go through the
provided ``store_workspace`` callback.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Protocol, runtime_checkable

import structlog
from structlog.typing import FilteringBoundLogger

from src.models import WorkspaceCredentials, WorkspaceInfo, WorkspaceSetup
from src.runtime.base import (
    ImageBuild,
    ImageInstanceInfo,
    ProgressCallback,
    RuntimeBackend,
    WorkspaceConfig,
)
from src.runtime.diagnostics import OperationRejectedError

from .capture_fence import CaptureFence
from .operation_journal import CheckpointHook, ScrubProofHook

logger = structlog.get_logger(__name__)

#: Persist credentials in a new workspace: runtime, instance, credentials, log.
CredentialsInjector = Callable[
    [RuntimeBackend, str, WorkspaceCredentials, FilteringBoundLogger],
    Awaitable[bool],
]
#: Hold one workspace's lifecycle lock (the registry's ``lifecycle``).
LifecycleContext = Callable[[uuid.UUID], AbstractAsyncContextManager[None]]


class WorkspaceReservations(Protocol):
    """Where new workspaces are reserved: the workspace registry."""

    def register_new_workspace(self, info: WorkspaceInfo) -> None:
        """Reserve a new workspace."""
        ...

    def discard_reservation(self, info: WorkspaceInfo) -> None:
        """Drop a reservation refused before any allocation."""
        ...


@runtime_checkable
class ImageBuilder(Protocol):
    """A runtime that builds images in disposable guests."""

    async def build_image(
        self, build: ImageBuild, progress_callback: ProgressCallback | None = None
    ) -> dict[str, str | int]:
        """Build and publish the image; return its path and sizes."""
        ...


class ImageManager:
    """Owns image build and image instance operations.

    Runtime lookup, workspace storage, and credential injection are provided by
    the runner composition root. New workspaces are reserved in
    ``reservations`` (the active registry).
    """

    def __init__(
        self,
        runtime: RuntimeBackend,
        get_cached: Callable[[uuid.UUID], WorkspaceInfo],
        reservations: WorkspaceReservations,
        credentials_injector: CredentialsInjector,
    ) -> None:
        self.capture_fence: CaptureFence | None = None
        self._runtime = runtime
        self._get_cached = get_cached
        self._reservations = reservations
        self.lifecycle_context: LifecycleContext | None = None
        #: Whether durable evidence proves the workspace credential-clean.
        self.scrub_proof_hook: ScrubProofHook | None = None
        self.checkpoint_hook: CheckpointHook | None = None
        self._credentials_injector = credentials_injector

    async def build_image(
        self, build: ImageBuild, progress_callback: ProgressCallback | None = None
    ) -> dict[str, str | int]:
        """Build runtime image from definition payload.

        Returns a dict containing ``image_path``.
        """
        if not build.image_path.strip():
            raise RuntimeError("image_path is required for qemu image builds")
        runtime = self._runtime
        if isinstance(runtime, ImageBuilder):
            return await runtime.build_image(build, progress_callback)
        raise RuntimeError("QEMU runtime does not support image builds")

    @asynccontextmanager
    async def _capture_context(
        self, workspace_id: uuid.UUID
    ) -> AsyncGenerator[None, None]:
        fence = self.capture_fence
        if fence is None:
            if self.lifecycle_context is None:
                yield
            else:
                async with self.lifecycle_context(workspace_id):
                    yield
        else:
            async with fence.capture(workspace_id):
                if self.lifecycle_context is None:
                    await fence.drain(workspace_id)
                    yield
                else:
                    async with self.lifecycle_context(workspace_id):
                        await fence.drain(workspace_id)
                        yield

    async def create_image_instance(
        self,
        workspace_id: uuid.UUID,
        name: str,
        *,
        image_instance_id: str | None = None,
        operation_id: str | None = None,
    ) -> ImageInstanceInfo:
        """Capture a workspace as an image instance (the runtime must support it).

        The image counts as credential-clean only when durable evidence proves
        the workspace scrubbed.
        """
        async with self._capture_context(workspace_id):
            info = self._get_cached(workspace_id)
            proven_clean = False
            if self.scrub_proof_hook is not None:
                proven_clean = await self.scrub_proof_hook(workspace_id)
            image = await self._runtime.create_image_instance(
                info.instance_id,
                name,
                image_instance_id=image_instance_id,
                operation_id=operation_id,
                credential_clean=proven_clean,
            )
            logger.info(
                "image_instance_created",
                workspace_id=str(workspace_id),
                image_ref=image.image_ref,
                name=name,
            )
            return image

    async def delete_image_reference(
        self,
        *,
        image_ref: str,
    ) -> str:
        """Delete a concrete runtime image reference without requiring a workspace.

        Returns 'deleted' or 'already_absent' to indicate the result.
        """
        if not image_ref.strip():
            raise RuntimeError("image_ref is required for qemu image deletion")
        try:
            await self._runtime.delete_image_instance(image_ref)
        except FileNotFoundError:
            logger.info("qemu_image_already_absent", image_ref=image_ref)
            return "already_absent"
        logger.info("qemu_image_deleted", image_ref=image_ref)
        return "deleted"

    async def create_workspace_from_image_instance(
        self,
        image_ref: str,
        new_workspace_id: uuid.UUID,
        setup: WorkspaceSetup,
    ) -> tuple[uuid.UUID, bool]:
        """Fence clone initialization against inventory while retaining leaf API."""
        if self.lifecycle_context is None:
            return await self._create_workspace_from_image_instance(
                image_ref, new_workspace_id, setup
            )
        async with self.lifecycle_context(new_workspace_id):
            return await self._create_workspace_from_image_instance(
                image_ref, new_workspace_id, setup
            )

    async def _create_workspace_from_image_instance(
        self,
        image_ref: str,
        new_workspace_id: uuid.UUID,
        setup: WorkspaceSetup,
    ) -> tuple[uuid.UUID, bool]:
        """Create a workspace from an image instance and inject credentials.

        Credentials remain on disk until a controlled stop.
        """
        info = WorkspaceInfo(
            workspace_id=new_workspace_id,
            instance_id="",
            status="creating",
        )
        self._reservations.register_new_workspace(info)
        resources = setup.resources
        try:
            instance_id = await self._runtime.create_workspace_from_image_instance(
                image_ref,
                WorkspaceConfig(
                    workspace_id=str(new_workspace_id),
                    image=image_ref,
                    qemu_vcpus=resources.vcpus,
                    qemu_memory_mb=resources.memory_mb,
                    qemu_disk_size_gb=resources.disk_size_gb,
                    guest_os=setup.guest_os,
                ),
            )
        except OperationRejectedError:
            # Refused before allocation: nothing remains to reconcile or remove.
            self._reservations.discard_reservation(info)
            raise

        info.instance_id = instance_id

        log = logger.bind(
            workspace_id=str(new_workspace_id),
            image_ref=image_ref,
        )
        log.info("workspace_created_from_image_instance")

        if self.checkpoint_hook is not None:
            await self.checkpoint_hook(
                new_workspace_id, "injecting", credentials_present=None
            )
        credentials_present = await self._credentials_injector(
            self._runtime, instance_id, setup.credentials, log
        )
        if self.checkpoint_hook is not None:
            await self.checkpoint_hook(
                new_workspace_id,
                "workspace:created",
                credentials_present=credentials_present,
            )
        info.status = "running"
        info.credentials_present = credentials_present
        return new_workspace_id, credentials_present

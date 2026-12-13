"""Workspace image capture admission, phase progression and replacement policy.

All policy checks run inside repository-owned transactions. Runner -> workspace
-> child locking, the initial command and replacement handoff remain atomic.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass

import structlog

from apps.credentials.services.credentials import CredentialSvc
from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.domain.provisioning import disk_size_for
from apps.runners.enums import TaskType
from apps.runners.models.images import CapturedImage, ImageInstance
from apps.runners.models.workspaces import (
    CaptureRequest,
    Task,
    Workspace,
    WorkspaceRecreateRequest,
)
from apps.runners.repositories.capture import CaptureRepository
from apps.runners.repositories.lifecycle import ChildFenceNotice
from apps.runners.repositories.workspace_operations import WorkspaceOperationRepository
from apps.runners.services.windows_activation import LicensedWorkspaceView
from common.exceptions import ConflictError, NotFoundError

from .recreate import RecreateService
from .workspace_capacity import WorkspaceCapacityService

logger = structlog.get_logger("apps.runners.capture_repository")

MAX_MESSAGE_LENGTH = 500


@dataclass(frozen=True)
class _ChildOutcome:
    """A capture whose current child finished, with its locked workspace."""

    request: CaptureRequest
    ws: Workspace
    child: Task


class CaptureService:
    """Own capture admission, phase progression and replacement eligibility."""

    @staticmethod
    def allocate(
        workspace_id: uuid.UUID,
        name: str = "",
        *,
        has_busy_agent: Callable[[uuid.UUID], bool],
        captured_image_id: uuid.UUID | None = None,
        message: str = "",
    ) -> tuple[Workspace, Task]:
        """Atomically reserve an automatic stop/capture/replace operation.

        ``has_busy_agent`` is the harness busy check, evaluated under the
        runner lock that also serializes agent run admission.
        """
        with CaptureRepository.lock_workspace(workspace_id) as ws:
            if WorkspaceOperationRepository.reserved_by_forced_deletion(
                ws.runner.organization_id, ws.id
            ):
                raise ConflictError("Workspace is reserved by approved image deletion")
            if (
                ws.active_operation
                or ws.current_task_id
                or WorkspaceOperationRepository.capture_active(ws.id)
            ):
                raise ConflictError(
                    "Workspace has an unresolved capture/lifecycle operation"
                )
            if WorkspaceOperationRepository.credentials_synchronizing(ws.id):
                raise ConflictError(
                    "Workspace credentials are synchronizing. "
                    "Wait for synchronization before capturing."
                )
            if ws.status not in ["running", "stopped"]:
                raise ConflictError("Capture requires a running or stopped workspace")
            if has_busy_agent(ws.id):
                raise ConflictError(
                    "An agent is active or waiting for an answer or approval. "
                    "Finish or stop it before capturing this workspace."
                )
            if ws.status == "stopped" and ws.credentials_present:
                raise ConflictError(
                    "Stopped guest still has credentials on disk or no scrub proof; "
                    "controlled resume and stop required"
                )
            if CaptureRepository.image_unavailable(ws.base_image_instance_id):
                raise ConflictError("Source image is retired or unavailable")
            WorkspaceCapacityService.ensure(
                ws.runner_id,
                (ws.qemu_vcpus, ws.qemu_memory_mb, ws.qemu_disk_size_gb),
                exclude_workspace_id=ws.id,
            )
            line = CaptureService._reserve_line(ws, name, captured_image_id)
            phase = "stop" if ws.status == "running" else "capture"
            # The image and first prepared command commit together, closing the old
            # allocation/transport preparation crash window for capture.
            request = CaptureRepository.create_request(
                ws,
                line,
                phase=phase,
                prior_running=ws.status == "running",
                message=(message or "").strip()[:MAX_MESSAGE_LENGTH],
            )
            task = CaptureService._child(request, ws, phase)
            CaptureRepository.refresh_workspace(ws)
            return ws, task

    @staticmethod
    def _reserve_line(
        ws: Workspace, name: str, captured_image_id: uuid.UUID | None
    ) -> CapturedImage:
        """Create a new image line or lock an existing one for the next version."""
        if captured_image_id is None:
            name = (name or "").strip()
            if not name:
                raise ConflictError("A name is required for a new image")
            return CaptureRepository.create_line(ws, name[:255])
        line = CaptureRepository.lock_line(captured_image_id, ws.runner.organization_id)
        if line is None or line.created_by_id != ws.created_by_id:
            raise NotFoundError("Captured image", str(captured_image_id))
        if line.status != CapturedImage.Status.ACTIVE.value:
            raise ConflictError("Image is being deleted; capture a new image instead")
        if line.runner_id != ws.runner_id:
            raise ConflictError(
                "New versions must be captured on the runner that stores the image"
            )
        line_guest_os = CaptureRepository.line_guest_os(line)
        if line_guest_os is not None and line_guest_os != ws.guest_os:
            # Workspaces update within a line, so its OS (and license) is fixed.
            raise ConflictError(
                "New versions must use the operating system of the image; "
                "capture a new image instead",
                code="image_os_mismatch",
            )
        if CaptureRepository.version_capturing(line):
            raise ConflictError("Another version of this image is being captured")
        return line

    @staticmethod
    def _child(request: CaptureRequest, ws: Workspace, phase: str) -> Task:
        """Allocate the next workflow-selected child inside the current lock."""
        kind = {
            "stop": TaskType.STOP_WORKSPACE,
            "capture": TaskType.CREATE_IMAGE_INSTANCE,
            "resume": TaskType.RESUME_WORKSPACE,
        }[phase]
        return CaptureRepository.create_child(request, ws, phase, kind)

    @staticmethod
    def tick() -> list[ChildFenceNotice]:
        """Allocate a child after terminal evidence, never during old execution."""
        ids = CaptureRepository.pending_ids()
        finished: list[ChildFenceNotice] = []
        for request_id in ids:
            # One broken capture must not stop the others from advancing.
            try:
                result = CaptureService.advance(request_id)
                if result:
                    finished.append(result)
            except Exception:
                logger.exception(
                    "capture_advance_failed",
                    request_id=str(request_id),
                    secret_safe=True,
                )

        return finished

    @staticmethod
    def advance(request_id: uuid.UUID) -> ChildFenceNotice | None:
        """Progress one child and return a final notification after commit."""
        with CaptureRepository.lock_request(request_id) as request:
            if request.phase in {"completed", "failed"}:
                return None
            # Phase coordinator uses workspace -> child lock order, allocation
            # and result handling must use the same workspace-first order.
            ws, child, command = CaptureRepository.lock_child(request)
            if child.status not in ["completed", "failed"]:
                return None
            fenced, notification = CaptureRepository.fence_child(
                request, ws, child, command
            )
            if fenced:
                return notification
            if CaptureService._next_child(_ChildOutcome(request, ws, child)):
                return None
            CaptureRepository.save_request(request, ["phase", "diagnostic"])
            CaptureRepository.clear_operation(ws)
            return ChildFenceNotice(
                workspace_id=str(ws.id),
                phase=request.phase,
                diagnostic=request.diagnostic,
            )

    @staticmethod
    def _next_child(outcome: _ChildOutcome) -> bool:
        """Act on a finished child per phase; True when the next child started."""
        match outcome.request.phase:
            case "stop":
                return CaptureService._after_stop(outcome)
            case "capture":
                return CaptureService._after_capture(outcome)
            case "resume":
                return CaptureService._after_resume(outcome)
            case _:
                return False

    @staticmethod
    def _after_stop(outcome: _ChildOutcome) -> bool:
        """Capture a cleanly stopped source; True when the next child started."""
        request, ws, child = outcome.request, outcome.ws, outcome.child
        if child.status != "completed" or ws.credentials_present:
            request.phase = "failed"
            request.diagnostic = (
                "Controlled stop did not confirm injected credential scrub"
            )
            CaptureRepository.fail_image(request.image_id)
            return False
        if CaptureRepository.image_unavailable(ws.base_image_instance_id):
            request.phase = "failed"
            request.diagnostic = "Source retired before capture command release"
            CaptureRepository.fail_image(request.image_id)
            return CaptureService._resume_source(request, ws, reserve=False)
        CaptureService._child(request, ws, "capture")
        return True

    @staticmethod
    def _after_capture(outcome: _ChildOutcome) -> bool:
        """Hand the source over to the new version, else resume it as it was.

        Known safe capture failures finish their runner execution and release
        the fence. Unknown/interrupted outcomes do not resume.
        """
        request, ws, child = outcome.request, outcome.ws, outcome.child
        if child.status == "failed":
            request.diagnostic = "Image capture failed: " + child.error
            CaptureRepository.save_request(request, ["diagnostic"])
        else:
            blocker = CaptureService._replacement_blocker(request, ws)
            if blocker is None:
                CaptureService._hand_off(request, ws)
                return True
            request.diagnostic = blocker
            CaptureRepository.save_request(request, ["diagnostic"])
        if CaptureService._resume_source(request, ws, reserve=True):
            return True
        request.phase = "completed" if child.status == "completed" else "failed"
        return False

    @staticmethod
    def _after_resume(outcome: _ChildOutcome) -> bool:
        """Finish the capture once the source runs again (or failed to)."""
        request, child = outcome.request, outcome.child
        request.phase = "completed" if request.image.status == "ready" else "failed"
        if child.status == "failed":
            image_result = (
                "Image retained; restart failed: "
                if request.image.status == "ready"
                else "Image capture and restart failed: "
            )
            request.diagnostic = image_result + child.error
        return False

    @staticmethod
    def _resume_source(
        request: CaptureRequest, ws: Workspace, *, reserve: bool
    ) -> bool:
        """Restart a source that ran before the capture; True when it starts.

        ``reserve`` also re-admits its runner resources first. A refused
        admission keeps the workspace stopped and says why.
        """
        if not (
            request.prior_running
            and not request.resume_suppressed
            and ws.status == "stopped"
        ):
            return False
        try:
            if reserve:
                WorkspaceCapacityService.ensure(
                    ws.runner_id,
                    (ws.qemu_vcpus, ws.qemu_memory_mb, ws.qemu_disk_size_gb),
                    exclude_workspace_id=ws.id,
                )
            WindowsLicenseAdmission().admit(LicensedWorkspaceView(ws))
        except ConflictError as exc:
            request.diagnostic += f"; workspace remains stopped: {exc}"
            return False
        CaptureService._child(request, ws, "resume")
        return True

    @staticmethod
    def _replacement_blocker(request: CaptureRequest, ws: Workspace) -> str | None:
        """Why the source cannot switch to the new version; None when it can.

        Nothing has been removed yet, so every blocker safely keeps the
        workspace on its previous version.
        """
        image = CaptureRepository.lock_image(request.image_id)
        if image.status != "ready" or not image.runner_ref:
            return "Image version was deleted during capture; workspace kept as is"
        if ws.status != "stopped":
            return "Workspace changed during capture; it stays on its previous version"
        try:
            CredentialSvc().resolve_workspace_credentials(ws)
        except Exception:
            # Keeps the workspace. Resolution errors can quote provider
            # responses: secret_safe keeps the exception's types and frames.
            logger.warning(
                "capture_credentials_unresolved",
                workspace_id=str(ws.id),
                exc_info=True,
                secret_safe=True,
            )
            return (
                f"Image saved as v{image.generation}, but workspace credentials "
                "cannot be resolved; the workspace stays on its previous version"
            )
        return CaptureService._admission_blocker(ws, image)

    @staticmethod
    def _admission_blocker(ws: Workspace, image: ImageInstance) -> str | None:
        """Why the runner cannot boot the source on the new version, if it cannot."""
        runner = ws.runner
        if (
            image.min_disk_size_gb
            and image.min_disk_size_gb > runner.qemu_max_disk_size_gb
        ):
            return (
                f"Image saved as v{image.generation}, but it exceeds the runner disk "
                "limit; the workspace stays on its previous version"
            )
        try:
            WorkspaceCapacityService.ensure(
                ws.runner_id,
                (
                    ws.qemu_vcpus,
                    ws.qemu_memory_mb,
                    disk_size_for(ws.qemu_disk_size_gb, image),
                ),
                exclude_workspace_id=ws.id,
            )
        except ConflictError as exc:
            return (
                f"Image saved as v{image.generation}, but replacement cannot reserve "
                f"runner resources: {exc}; the workspace stays on its previous version"
            )
        try:
            # The replacement boots the stopped source again (running cap).
            WindowsLicenseAdmission().admit_recreate(LicensedWorkspaceView(ws))
        except ConflictError as exc:
            return (
                f"Image saved as v{image.generation}, but the workspace cannot "
                f"start: {exc} It stays on its previous version"
            )
        return None

    @staticmethod
    def _hand_off(request: CaptureRequest, ws: Workspace) -> None:
        """Atomically finish the capture and recreate the source on the new version."""
        request.phase = "completed"
        CaptureRepository.save_request(request, ["phase", "diagnostic"])
        # Cloned repositories are part of the captured image from now on.
        CaptureRepository.clear_repos(ws)
        RecreateService.begin(
            ws,
            CaptureRepository.image(request.image_id),
            reason=WorkspaceRecreateRequest.Reason.CAPTURE,
            final_running=request.prior_running and not request.resume_suppressed,
        )

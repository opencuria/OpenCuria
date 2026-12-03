"""Transport-neutral lifecycle commands with explicit terminal outcomes."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import structlog

from src.generated import realtime_runner as protocol
from src.runtime.diagnostics import (
    INVALID_RESOURCES,
    OperationRejectedError,
    failure_code,
)
from src.service import WorkspaceService

from .evidence import WorkspaceEvidence

logger = structlog.get_logger(__name__)

RESOURCE_FIELDS = ("qemu_vcpus", "qemu_memory_mb", "qemu_disk_size_gb")


@dataclass(frozen=True)
class CommandResult:
    """One terminal outcome and optional request acknowledgement.

    ``retryable`` is False when the same request would fail the same way, so
    automatic retries cannot help.
    """

    event: str
    data: dict
    response: dict | None = None
    retryable: bool = True


def failure_fields(exc: Exception) -> dict[str, str]:
    """Describe a failure by stable code; the journal replaces the message."""
    return {"error": str(exc), "diagnostic_code": failure_code(exc)}


def workspace_failure(
    task_id: str, exc: Exception, evidence: dict | None = None, **fields: str
) -> CommandResult:
    """Report a workspace failure; refusals are known outcomes and never retried."""
    rejected = isinstance(exc, OperationRejectedError)
    data = {
        "task_id": task_id,
        **fields,
        **failure_fields(exc),
        **(evidence if evidence is not None else {"outcome_known": False}),
    }
    if rejected:
        # Nothing changed, so the observed state is the outcome.
        data["outcome_known"] = True
    return CommandResult("workspace:error", data, retryable=not rejected)


def required_resources(data: dict) -> dict[str, int]:
    """Read explicit resource settings, refusing missing or malformed values."""
    try:
        return {field: int(data[field]) for field in RESOURCE_FIELDS}
    except (KeyError, TypeError, ValueError) as exc:
        raise OperationRejectedError(
            INVALID_RESOURCES, "Missing or malformed QEMU resource settings"
        ) from exc


class CommandHandler(Protocol):
    """Application port used by persistent execution, independent of Socket.IO."""

    async def execute(self, event: str, data: dict[str, Any]) -> CommandResult:
        """Perform the requested effect and return its terminal outcome."""
        ...


class LifecycleCommands:
    """Adapt lifecycle and image managers to the runner command protocol."""

    def __init__(
        self,
        service: WorkspaceService,
        evidence: WorkspaceEvidence,
        progress: protocol.RunnerToBackendEventEmitter,
    ) -> None:
        self._service = service
        self._evidence = evidence
        self._publish_progress = progress
        self._handlers: dict[
            str, Callable[[dict[str, Any]], Awaitable[CommandResult]]
        ] = {
            protocol.TASK_CREATE_WORKSPACE: self.on_create_workspace,
            protocol.TASK_BUILD_IMAGE: self.on_build_image,
            protocol.TASK_STOP_WORKSPACE: self.on_stop_workspace,
            protocol.TASK_RESUME_WORKSPACE: self.on_resume_workspace,
            protocol.TASK_UPDATE_WORKSPACE: self.on_update_workspace,
            protocol.TASK_INJECT_CREDENTIALS: self.on_inject_credentials,
            protocol.TASK_REMOVE_WORKSPACE: self.on_remove_workspace,
            protocol.TASK_CREATE_IMAGE_INSTANCE: self.on_create_image_instance,
            protocol.TASK_DELETE_IMAGE_INSTANCE: self.on_delete_image_instance,
            protocol.TASK_CREATE_WORKSPACE_FROM_IMAGE_INSTANCE: (
                self.on_create_workspace_from_image_instance
            ),
        }

    async def execute(self, event: str, data: dict[str, Any]) -> CommandResult:
        """Execute one supported command without depending on a transport adapter."""
        return await self._handlers[event](data)

    async def _progress(self, data: protocol.ImageBuildProgress) -> None:
        """Progress delivery is best effort; transport loss cannot cancel effects."""
        event = protocol.IMAGE_BUILD_PROGRESS
        try:
            await self._publish_progress(event, data)
        except Exception:  # noqa: BLE001 -- inspection/transport is not proof
            logger.debug("command_progress_offline", command_event=event)

    async def _workspace_failure_evidence(
        self, workspace_id: uuid.UUID
    ) -> dict[str, object]:
        """Report inspected runtime state and incarnation-bound credential proof."""
        evidence: dict[str, object] = {"outcome_known": False}
        try:
            observed = await self._service.workspace_incarnation(str(workspace_id))
            if not observed or observed[1] not in {"running", "exited", "stopped"}:
                return evidence
            incarnation, state = observed
            evidence["observed_status"] = state
            proof = await self._evidence.journal.call(
                self._evidence.journal.proof, str(workspace_id), incarnation
            )
            # Lifecycle marks credentials unknown before a potentially partial scrub.
            # An older running checkpoint cannot prove what remains after that write.
            registry = getattr(self._service, "registry", None)
            if registry is not None:
                info = registry.get_cached(workspace_id)
                if info.credentials_present is None:
                    return evidence
            if proof and proof.get("state") == state:
                credentials_present = proof.get("credentials_present")
                if isinstance(credentials_present, bool):
                    evidence.update(
                        credentials_present=credentials_present, outcome_known=True
                    )
        except Exception:  # noqa: BLE001 -- inspection/transport is not proof
            # Neither stale cache entries nor a failed inspection prove an outcome.
            logger.debug(
                "workspace_evidence_unavailable", workspace_id=str(workspace_id)
            )
        return evidence

    async def _activation(self, workspace_id: uuid.UUID, data: dict) -> dict:
        """Apply a requested Windows license; the result travels with the event.

        The request may carry a product key and is never journaled; the result
        is ``{status, code}`` only and uses its own key so it is kept.
        """
        service = getattr(self._service, "windows_activation", None)
        request = data.get("windows_activation")
        if service is None or request is None:
            return {}
        return {
            "windows_activation_result": await service.activate(workspace_id, request)
        }

    async def on_create_workspace(self, data: dict) -> CommandResult:
        """Create workspace and return one terminal outcome."""
        task_id = data.get("task_id", str(uuid.uuid4()))
        raw_ws_id = data.get("workspace_id")
        workspace_id = uuid.UUID(raw_ws_id) if raw_ws_id else None
        log = logger.bind(task_id=task_id)
        log.info("task_received", task="create_workspace")
        try:
            ws_id, credentials_present = await self._service.lifecycle.create_workspace(
                repos=data.get("repos", []),
                qemu_vcpus=data.get("qemu_vcpus"),
                qemu_memory_mb=data.get("qemu_memory_mb"),
                qemu_disk_size_gb=data.get("qemu_disk_size_gb"),
                env_vars=data.get("env_vars", {}),
                files=data.get("files", []),
                ssh_keys=data.get("ssh_keys", []),
                workspace_id=workspace_id,
                base_image_path=data.get("base_image_path") or None,
                guest_os=data.get("guest_os"),
            )
            result = CommandResult(
                "workspace:created",
                {
                    "task_id": task_id,
                    "workspace_id": str(ws_id),
                    "status": "created",
                    "credentials_present": credentials_present,
                    **await self._activation(ws_id, data),
                },
            )
            log.info("task_completed", workspace_id=str(ws_id))
        except Exception as exc:
            result = workspace_failure(task_id, exc)
            log.exception("task_failed")
        return result

    async def on_build_image(self, data: dict) -> CommandResult:
        """Build image and return one terminal outcome."""
        task_id = data.get("task_id", str(uuid.uuid4()))
        build_job_id = data.get("build_job_id", "")
        log = logger.bind(task_id=task_id, build_job_id=build_job_id)
        log.info("task_received", task="build_image")
        try:

            async def _progress(line: str) -> None:
                await self._progress(
                    {"task_id": task_id, "build_job_id": build_job_id, "line": line}
                )

            result = await self._service.images.build_image(
                build_job_id=build_job_id,
                base_distro=data.get("base_distro", ""),
                init_script=data.get("init_script", ""),
                image_path=data.get("image_path", ""),
                operation_id=data.get("operation_id"),
                image_instance_id=data.get("image_instance_id"),
                progress_callback=_progress,
            )
            result = CommandResult(
                "image:built",
                {
                    "task_id": task_id,
                    "build_job_id": build_job_id,
                    "image_path": result.get("image_path", ""),
                    **{
                        key: result[key]
                        for key in ("min_disk_size_gb", "virtual_size_bytes")
                        if key in result
                    },
                },
            )
        except Exception as exc:
            result = CommandResult(
                "image:build_failed",
                {
                    "task_id": task_id,
                    "build_job_id": build_job_id,
                    **failure_fields(exc),
                },
            )
            log.exception("image_build_failed")
        return result

    async def on_stop_workspace(self, data: dict) -> CommandResult:
        """Stop workspace and return one terminal outcome."""
        task_id = data.get("task_id", str(uuid.uuid4()))
        workspace_id = uuid.UUID(data["workspace_id"])
        log = logger.bind(task_id=task_id, workspace_id=str(workspace_id))
        try:
            credentials_present = await self._service.lifecycle.stop_workspace(
                workspace_id
            )
            result = CommandResult(
                "workspace:stopped",
                {
                    "task_id": task_id,
                    "workspace_id": str(workspace_id),
                    "credentials_present": credentials_present,
                },
            )
            log.info("workspace_stopped")
        except Exception as exc:
            result = workspace_failure(
                task_id, exc, await self._workspace_failure_evidence(workspace_id)
            )
            log.exception("stop_failed")
        return result

    async def on_resume_workspace(self, data: dict) -> CommandResult:
        """Resume workspace and return one terminal outcome."""
        task_id = data.get("task_id", str(uuid.uuid4()))
        workspace_id = uuid.UUID(data["workspace_id"])
        log = logger.bind(task_id=task_id, workspace_id=str(workspace_id))
        try:
            credentials_present = await self._service.lifecycle.resume_workspace(
                workspace_id,
                qemu_vcpus=data.get("qemu_vcpus"),
                qemu_memory_mb=data.get("qemu_memory_mb"),
                qemu_disk_size_gb=data.get("qemu_disk_size_gb"),
                env_vars=data.get("env_vars", {}),
                files=data.get("files", []),
                ssh_keys=data.get("ssh_keys", []),
            )
            result = CommandResult(
                "workspace:resumed",
                {
                    "task_id": task_id,
                    "workspace_id": str(workspace_id),
                    "credentials_present": credentials_present,
                    **await self._activation(workspace_id, data),
                },
            )
            log.info("workspace_resumed")
        except Exception as exc:
            result = workspace_failure(
                task_id, exc, await self._workspace_failure_evidence(workspace_id)
            )
            log.exception("resume_failed")
        return result

    async def on_update_workspace(self, data: dict) -> CommandResult:
        """Update workspace and return one terminal outcome."""
        task_id = data.get("task_id", str(uuid.uuid4()))
        workspace_id = uuid.UUID(data["workspace_id"])
        log = logger.bind(task_id=task_id, workspace_id=str(workspace_id))
        try:
            await self._service.lifecycle.update_workspace_resources(
                workspace_id, **required_resources(data)
            )
            result = CommandResult(
                "workspace:updated",
                {"task_id": task_id, "workspace_id": str(workspace_id)},
            )
            log.info("workspace_updated")
        except Exception as exc:
            result = workspace_failure(task_id, exc)
            log.exception("update_workspace_failed")
        return result

    async def on_inject_credentials(self, data: dict) -> CommandResult:
        """Inject credentials and return one terminal outcome."""
        task_id = data.get("task_id", str(uuid.uuid4()))
        workspace_id = uuid.UUID(data["workspace_id"])
        log = logger.bind(task_id=task_id, workspace_id=str(workspace_id))
        try:
            credentials_present = await self._service.lifecycle.inject_credentials(
                workspace_id,
                env_vars=data.get("env_vars", {}),
                files=data.get("files", []),
                ssh_keys=data.get("ssh_keys", []),
            )
            result = CommandResult(
                "workspace:credentials_injected",
                {
                    "task_id": task_id,
                    "workspace_id": str(workspace_id),
                    "credentials_present": credentials_present,
                },
            )
            log.info(
                "workspace_credentials_injected",
                credentials_present=credentials_present,
            )
            return CommandResult(
                result.event,
                result.data,
                {"ok": True, "credentials_present": credentials_present},
            )
        except Exception as exc:
            evidence = await self._workspace_failure_evidence(workspace_id)
            result = workspace_failure(task_id, exc, evidence)
            log.exception("inject_credentials_failed")
            # Unlike the journal record, this reply is not sanitized later.
            response = {
                key: result.data[key]
                for key in (
                    "diagnostic_code",
                    "outcome_known",
                    "observed_status",
                    "credentials_present",
                )
                if key in result.data
            }
            return CommandResult(
                result.event,
                result.data,
                {"ok": False, **response},
                retryable=result.retryable,
            )

    async def on_remove_workspace(self, data: dict) -> CommandResult:
        """Remove workspace and return one terminal outcome."""
        task_id = data.get("task_id", str(uuid.uuid4()))
        workspace_id = uuid.UUID(data["workspace_id"])
        log = logger.bind(task_id=task_id, workspace_id=str(workspace_id))
        try:
            if not self._service.registry.workspace_exists(workspace_id):
                await self._service.registry.sync_from_runtime()
            already_absent = not self._service.registry.workspace_exists(workspace_id)
            await self._service.lifecycle.remove_workspace(workspace_id)
            await self._service.registry.sync_from_runtime()
            if self._service.registry.workspace_exists(workspace_id):
                raise RuntimeError("Runtime removal could not be verified")
            result = CommandResult(
                "workspace:removed",
                {
                    "task_id": task_id,
                    "workspace_id": str(workspace_id),
                    "result": "already_absent" if already_absent else "deleted",
                    "already_absent": already_absent,
                },
            )
            log.info("workspace_removed", already_absent=already_absent)
        except Exception as exc:
            result = workspace_failure(task_id, exc)
            log.exception("remove_failed")
        return result

    async def on_create_image_instance(self, data: dict) -> CommandResult:
        """Capture a workspace as an image instance; return one terminal outcome."""
        task_id = data.get("task_id", str(uuid.uuid4()))
        workspace_id = uuid.UUID(data["workspace_id"])
        name = data["name"]
        log = logger.bind(task_id=task_id, workspace_id=str(workspace_id))
        log.info("task_received", task="create_image_instance")
        try:
            image = await self._service.images.create_image_instance(
                workspace_id,
                name,
                image_instance_id=data.get("image_instance_id"),
                operation_id=data.get("operation_id"),
            )
            result = CommandResult(
                "image_instance:created",
                {
                    "task_id": task_id,
                    "workspace_id": str(workspace_id),
                    "image_ref": image.image_ref,
                    "name": image.name,
                    "created_at": image.created_at.isoformat()
                    if isinstance(image.created_at, datetime)
                    else str(image.created_at),
                    "size_bytes": image.size_bytes,
                    **{
                        key: getattr(image, key)
                        for key in ("min_disk_size_gb", "virtual_size_bytes")
                        if getattr(image, key, None) is not None
                    },
                },
            )
            log.info("image_instance_created", image_ref=image.image_ref)
        except Exception as exc:
            result = CommandResult(
                "image_instance:failed",
                {
                    "task_id": task_id,
                    "workspace_id": str(workspace_id),
                    **failure_fields(exc),
                },
            )
            log.exception("create_image_instance_failed")
        return result

    async def on_delete_image_instance(self, data: dict) -> CommandResult:
        """Delete an image instance by runner reference; return one terminal outcome."""
        task_id = data.get("task_id", str(uuid.uuid4()))
        image_ref = data["image_ref"]
        image_instance_id = data.get("image_instance_id", "")
        log = logger.bind(task_id=task_id, image_ref=image_ref)
        try:
            result = await self._service.images.delete_image_reference(
                image_ref=image_ref
            )
            result = CommandResult(
                "image_instance:deleted",
                {
                    "task_id": task_id,
                    "image_instance_id": image_instance_id,
                    "image_ref": image_ref,
                    "result": result,
                    "already_absent": result == "already_absent",
                },
            )
            log.info("image_instance_deleted", image_ref=image_ref, result=result)
        except Exception as exc:
            result = CommandResult(
                "image_instance:delete_failed",
                {"task_id": task_id, **failure_fields(exc)},
            )
            log.exception("delete_image_instance_failed")
        return result

    async def on_create_workspace_from_image_instance(
        self, data: dict
    ) -> CommandResult:
        task_id = data.get("task_id", str(uuid.uuid4()))
        image_ref = data["image_ref"]
        raw_ws_id = data.get("workspace_id")
        new_workspace_id = uuid.UUID(raw_ws_id) if raw_ws_id else uuid.uuid4()
        log = logger.bind(task_id=task_id, image_ref=image_ref)
        log.info("task_received", task="create_workspace_from_image_instance")
        try:
            (
                ws_id,
                credentials_present,
            ) = await self._service.images.create_workspace_from_image_instance(
                image_ref=image_ref,
                new_workspace_id=new_workspace_id,
                qemu_vcpus=data.get("qemu_vcpus"),
                qemu_memory_mb=data.get("qemu_memory_mb"),
                qemu_disk_size_gb=data.get("qemu_disk_size_gb"),
                env_vars=data.get("env_vars", {}),
                files=data.get("files", []),
                ssh_keys=data.get("ssh_keys", []),
                guest_os=data.get("guest_os"),
            )
            result = CommandResult(
                "workspace:created",
                {
                    "task_id": task_id,
                    "workspace_id": str(ws_id),
                    "status": "created",
                    "credentials_present": credentials_present,
                    **await self._activation(ws_id, data),
                },
            )
            log.info("workspace_created_from_image_instance", workspace_id=str(ws_id))
        except Exception as exc:
            result = workspace_failure(task_id, exc, workspace_id=str(new_workspace_id))
            log.exception("clone_failed")
        return result

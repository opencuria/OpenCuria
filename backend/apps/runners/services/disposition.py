"""Operator workflow shared by REST and automatic reconciliation."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, TypedDict

import structlog
from asgiref.sync import sync_to_async

from apps.accounts.models import APIKeyPermission
from apps.accounts.services.admins import is_instance_admin, require_instance_admin
from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.organizations.services import OrganizationService
from apps.runners.domain.json_guards import is_mapping, is_object
from apps.runners.repositories.disposition import (
    DispositionRepository,
    DispositionState,
)
from apps.runners.repositories.lifecycle import OperationRepository
from apps.runners.schemas.runners import (
    OperationReconciledOut,
    OperationReleasedOut,
    OperationRetriedOut,
)
from apps.runners.services.windows_activation import LicensedWorkspaceView
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.generated import realtime_frontend as frontend_events
from common.generated import realtime_runner as runner_events

from .operation_results import apply_result
from .runner_diagnostics import recovered_message

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.infra.frontend_bus import FrontendBusService
    from apps.runners.services.ports import RunnerTransport

logger = structlog.get_logger(__name__)

#: API-key scope a retry needs, per retryable lifecycle task type.
RETRY_PERMISSIONS = {
    "stop_workspace": APIKeyPermission.WORKSPACES_STOP,
    "resume_workspace": APIKeyPermission.WORKSPACES_RESUME,
    "remove_workspace": APIKeyPermission.WORKSPACES_DELETE,
}
RECOVERY_BLOCKED_CODES = {"publication_ownership_conflict"}
#: Task types whose recovery a publication conflict may block.
_PUBLISHING_TASK_TYPES = {"build_image", "create_image_instance"}
_CREATION_TASK_TYPES = {"create_workspace", "create_workspace_from_image_instance"}
#: Actions that close an attempt without its outcome.
_INTERRUPTED_ACTIONS = {"acknowledge_interrupted", "recover_interrupted"}
_DISPOSITIONS = {*_INTERRUPTED_ACTIONS, "retry"}
#: Workspace status after recovery, per observed guest state; others fail.
_RECOVERED_STATUSES = {"running": "running", "stopped": "stopped", "exited": "stopped"}
#: Retries per operation that disposition may queue.
_RETRY_LIMIT = 2

#: Runner evidence about a lifecycle attempt (journal state and outcome).
Evidence = Mapping[str, object]
OperationAction = Literal["reconcile", "retry", "acknowledge_interrupted"]


class DispositionServices(Protocol):
    """The runner service graph disposition notifies and calls through."""

    @property
    def frontend_bus(self) -> FrontendBusService:
        """The /frontend notification bus."""
        ...

    @property
    def workspaces(self) -> type[WorkspaceRepository]:
        """The workspace repository."""
        ...

    @property
    def runner_transport(self) -> RunnerTransport:
        """The Socket.IO transport towards connected runners."""
        ...


class OperationSummary(TypedDict):
    """A lifecycle operation without recipes, repository URLs or credentials."""

    operation_id: str
    task_type: str
    status: str
    phase: str
    runner_id: str
    target: str
    attempt: int
    diagnostic: str
    intervention_required: bool


class OperationInspection(OperationSummary):
    """An operation with the runner's evidence and the next permitted steps."""

    evidence: Evidence
    permitted_actions: list[OperationAction]
    review_message: str


@dataclass(frozen=True)
class _Attempt:
    """A runner-reported attempt bound to its operation and runner session."""

    runner_id: str
    sid: str
    row: DispositionState
    identity: Mapping[str, object]


def _same_identity(reported: object, expected: Mapping[str, object]) -> bool:
    """Tell whether reported evidence names exactly the expected attempt."""
    if not is_mapping(reported):
        return False
    return all(reported.get(key) == value for key, value in expected.items())


def _bound_attempt(runner_id: str, sid: str, evidence: Evidence) -> _Attempt | None:
    """Bind evidence to the operation it names, on the runner's live session."""
    identity = evidence.get("identity")
    if not is_object(identity):
        return None
    row = DispositionRepository.for_runner(
        runner_id, str(identity.get("operation_id", ""))
    )
    if row is None or row.runner.sid != sid or not row.runner.is_online:
        return None
    if not _same_identity(identity, row.identity) or not evidence.get("instance_id"):
        return None
    return _Attempt(runner_id=runner_id, sid=sid, row=row, identity=identity)


def _still_open(evidence: Evidence) -> bool:
    """Tell whether the runner holds the attempt open with an unknown outcome."""
    return (
        isinstance(evidence.get("instance_id"), str)
        and evidence.get("status") == "unknown"
        and evidence.get("execution_finished") is False
        and evidence.get("quiescent") is False
    )


def _blocked_diagnostic(row: DispositionState, evidence: Evidence) -> str | None:
    """Return the diagnostic of a proven permanent recovery blocker, if any."""
    blocked_code = evidence.get("recovery_blocked_code")
    diagnostic = evidence.get("diagnostic")
    if not isinstance(blocked_code, str) or blocked_code not in RECOVERY_BLOCKED_CODES:
        return None
    if (
        row.task_type not in _PUBLISHING_TASK_TYPES
        or not isinstance(diagnostic, str)
        or not diagnostic.strip()
    ):
        return None
    if not _still_open(evidence):
        return None
    return f"Automatic recovery blocked ({blocked_code}): " + diagnostic.strip()[:1000]


def _notify_released(services: DispositionServices, row: DispositionState) -> None:
    """Announce that a workspace's blocking operation ended."""
    if not row.workspace_id:
        return
    services.frontend_bus.forward_workspace_operation(str(row.workspace_id), None)
    workspace = services.workspaces.get_by_id(row.workspace_id)
    if workspace is not None:
        services.frontend_bus.forward_workspace_status(workspace)


def _require_attention(
    services: DispositionServices, attempt: _Attempt, evidence: Evidence
) -> bool:
    """Retain an operation for administrator repair after a proven blocker."""
    diagnostic = _blocked_diagnostic(attempt.row, evidence)
    if diagnostic is None:
        return False
    changed = OperationRepository.require_attention(
        attempt.runner_id, attempt.sid, attempt.identity, diagnostic
    )
    if changed and attempt.row.workspace_id:
        workspace_id = str(attempt.row.workspace_id)
        services.frontend_bus.forward_workspace_operation(workspace_id, None)
        services.frontend_bus.forward_to_frontend(
            frontend_events.WORKSPACE_ERROR,
            {"workspace_id": workspace_id, "error": diagnostic},
            workspace_id,
        )
    return changed


def _apply_known_outcome(
    services: DispositionServices, attempt: _Attempt, evidence: Evidence
) -> bool:
    """Apply the journal's known result while the runner session still holds."""
    event = evidence.get("event", "")
    result = evidence.get("result", {})
    with DispositionRepository.locked(attempt.row) as repository:
        current = repository.state()
        if current.runner.sid != attempt.sid or not current.runner.is_online:
            return False
        return apply_result(
            services,
            attempt.runner_id,
            event if isinstance(event, str) else "",
            result if is_mapping(result) else {},
        )


def _recover_interrupted(
    services: DispositionServices, attempt: _Attempt, evidence: Evidence
) -> bool:
    """Close a finished, quiescent attempt whose outcome is unknown."""
    try:
        dispose(attempt.row, evidence, "recover_interrupted")
    except ConflictError:
        return False
    _notify_released(services, attempt.row)
    return True


def _is_admin(user: User, organization_id: uuid.UUID, state: DispositionState) -> bool:
    """Tell whether *user* administers the organization (instance: the instance).

    Operations of an instance runner that no workspace owns are the instance's.
    """
    if _instance_operation(state):
        return is_instance_admin(user)
    try:
        OrganizationService().require_admin(user, organization_id)
    except AuthenticationError:
        return False
    return True


def _instance_operation(state: DispositionState) -> bool:
    """Whether the operation belongs to the instance instead of an organization."""
    return not state.workspace_id and state.runner.organization_id is None


def _require_fresh_proof(
    state: DispositionState, evidence: Evidence, action: str
) -> None:
    """Refuse a disposition without fresh proof for the exact attempt."""
    if (
        not evidence.get("instance_id")
        or not evidence.get("execution_finished")
        or not evidence.get("quiescent")
        or evidence.get("status") not in {"terminal", "unknown"}
    ):
        raise ConflictError(
            "No fresh proof of finished execution and complete resource scan"
        )
    if not _same_identity(evidence.get("identity", {}), state.identity):
        raise ConflictError("Runner evidence identity mismatch")
    if action in _INTERRUPTED_ACTIONS and evidence.get("outcome_known"):
        raise ConflictError(
            "Known outcome must be reconciled, not acknowledged as interrupted"
        )


def _require_current_owner(
    current: DispositionState, state: DispositionState, action: str
) -> None:
    """Refuse when the session changed or another operation owns the workspace."""
    if current.runner.sid != state.runner.sid or not current.runner.is_online:
        raise ConflictError("Runner session changed during inspection")
    if current.workspace_id and current.current_task_id not in {
        None,
        current.operation_id,
    }:
        raise ConflictError("Another operation owns the workspace")
    if (
        action == "recover_interrupted"
        and current.workspace_id
        and current.current_task_id != current.operation_id
    ):
        raise ConflictError("The interrupted operation no longer owns the workspace")


def _require_permitted(
    current: DispositionState, evidence: Evidence, action: str
) -> None:
    """Refuse unsupported actions, exhausted or unproven retries, and closed work."""
    if action == "retry" and current.retry_count >= _RETRY_LIMIT:
        raise ConflictError("Safe retry limit reached")
    if action == "retry" and (
        evidence.get("status") != "terminal"
        or current.task_type not in RETRY_PERMISSIONS
        or not evidence.get("outcome_known")
        or evidence.get("event") != "workspace:error"
    ):
        raise ConflictError("Only proven finished failed start/stop/remove may retry")
    if action not in _DISPOSITIONS:
        raise ConflictError("Unsupported disposition")
    if current.status == "completed" or current.phase == "disposed":
        raise ConflictError("Operation already resolved")


def _released_status(
    current: DispositionState,
    evidence: Evidence,
    repository: DispositionRepository,
    *,
    automatic: bool,
) -> str | None:
    """Return the status a released workspace keeps."""
    if not current.workspace_id:
        return current.workspace_status
    if current.task_type in _CREATION_TASK_TYPES:
        return "failed"
    if current.task_type == "remove_workspace":
        return "failed" if repository.has_recreate_request() else "delete_failed"
    if automatic:
        observed = evidence.get("workspace_status")
        if not isinstance(observed, str):
            return "failed"
        return _RECOVERED_STATUSES.get(observed, "failed")
    return current.workspace_status


def _recovered_credentials_present(
    current: DispositionState, evidence: Evidence, *, automatic: bool
) -> bool | None:
    """Return the credential presence a recovery proved, if it proved one."""
    if not automatic:
        return None
    present = evidence.get("credentials_present")
    if isinstance(present, bool):
        return present
    return True if current.task_type == "inject_credentials" else None


def dispose(
    state: DispositionState, evidence: Evidence, action: str
) -> OperationRetriedOut | OperationReleasedOut:
    """Revalidate a preauthorized disposition and apply it atomically."""
    _require_fresh_proof(state, evidence, action)
    with DispositionRepository.locked(state) as repository:
        current = repository.state()
        _require_current_owner(current, state, action)
        _require_permitted(current, evidence, action)
        automatic = action == "recover_interrupted"
        result = evidence.get("result")
        repository.fail_task(
            recovered_message(result if is_mapping(result) else None)
            if automatic
            else "Interrupted execution acknowledged after fresh runtime scan; "
            "no resources deleted or recreated"
        )
        if action in _INTERRUPTED_ACTIONS:
            repository.interrupt_children(
                capture_diagnostic=(
                    "Interrupted child closed; resources preserved, "
                    "no automatic restart"
                ),
                recreate_diagnostic=(
                    "Interrupted reset closed; retry the reset or delete the workspace"
                ),
            )
        observed = evidence.get("workspace_status")
        repository.release(
            _released_status(current, evidence, repository, automatic=automatic),
            credentials_present=_recovered_credentials_present(
                current, evidence, automatic=automatic
            ),
            observed_status=observed if isinstance(observed, str) else None,
        )
        if action == "retry":
            workspace = repository.workspace()
            if current.task_type == "resume_workspace" and workspace is not None:
                WindowsLicenseAdmission().admit(LicensedWorkspaceView(workspace))
            new_id = repository.create_retry(current.retry_count + 1)
            return OperationRetriedOut(
                operation_id=str(new_id),
                previous_operation_id=str(current.operation_id),
            )
        return OperationReleasedOut(
            operation_id=str(current.operation_id),
            released=True,
            resources_preserved=True,
        )


class DispositionService:
    """Inspect is non-destructive, including offline; disposition requires proof."""

    @staticmethod
    def recover_inspection(
        services: DispositionServices, runner_id: str, sid: str, evidence: Evidence
    ) -> bool:
        """Resolve sealed interrupted attempts automatically, without replaying work.

        Unknown execution outcomes remain failed history. A fresh, complete
        runtime observation only releases the reservation after the runner has
        fenced the exact identity against delayed delivery and ongoing effects.
        """
        attempt = _bound_attempt(runner_id, sid, evidence)
        if attempt is None:
            return False
        if evidence.get("recovery_blocked_code") is not None:
            return _require_attention(services, attempt, evidence)
        if (
            evidence.get("status") != "terminal"
            or evidence.get("execution_finished") is not True
        ):
            return False
        if evidence.get("outcome_known") is True:
            return _apply_known_outcome(services, attempt, evidence)
        if (
            evidence.get("outcome_known") is not False
            or evidence.get("quiescent") is not True
        ):
            return False
        return _recover_interrupted(services, attempt, evidence)

    @staticmethod
    def authorized(
        user: User,
        organization_id: uuid.UUID,
        operation_id: uuid.UUID,
        *,
        admin: bool = False,
    ) -> DispositionState:
        """Owners inspect workspace operations; org admins inspect every operation.

        Instance admins inspect the operations of instance runners that no
        workspace owns.
        """
        organizations = OrganizationService()
        organizations.require_membership(user, organization_id)
        state = DispositionRepository.get(
            organization_id, operation_id, instance=is_instance_admin(user)
        )
        if state is None:
            raise NotFoundError("Operation", str(operation_id))
        if _instance_operation(state):
            require_instance_admin(user)
        elif admin or not state.workspace_id or state.workspace_owner_id != user.id:
            organizations.require_admin(user, organization_id)
        return state

    @staticmethod
    def _summary(state: DispositionState) -> OperationSummary:
        """Hide recipes, repository URLs and credential associations."""
        return OperationSummary(
            operation_id=str(state.operation_id),
            task_type=state.task_type,
            status=state.status,
            phase=state.phase,
            runner_id=str(state.runner.id),
            target=state.identity["target"],
            attempt=state.identity["attempt"],
            diagnostic=state.diagnostic,
            intervention_required=state.phase in {"intervention", "attention_required"},
        )

    @staticmethod
    def permitted_actions(
        state: DispositionState,
        evidence: Evidence,
        user: User,
        organization_id: uuid.UUID,
    ) -> list[OperationAction]:
        """Presentation-only eligibility from current inspection; POST revalidates."""
        if state.status == "completed" or state.phase == "disposed":
            return []
        identity = evidence.get("identity", {})
        if not is_mapping(identity):
            return []
        terminal = evidence.get("status") == "terminal"
        known = bool(evidence.get("outcome_known"))
        finished = bool(evidence.get("execution_finished"))
        actions: list[OperationAction] = (
            ["reconcile"] if terminal and known and finished else []
        )
        safe = bool(
            _same_identity(identity, state.identity)
            and finished
            and evidence.get("instance_id")
            and evidence.get("quiescent")
        )
        if safe and terminal and known and _retryable(state, evidence):
            actions.append("retry")
        if (
            safe
            and not known
            and evidence.get("status") in {"terminal", "unknown"}
            and _is_admin(user, organization_id, state)
        ):
            actions.append("acknowledge_interrupted")
        return actions

    @staticmethod
    def retry_permission(
        user: User, organization_id: uuid.UUID, operation_id: uuid.UUID
    ) -> APIKeyPermission | None:
        """Return the API-key scope retrying the operation needs, if retryable."""
        row = DispositionService.authorized(user, organization_id, operation_id)
        return RETRY_PERMISSIONS.get(row.task_type)

    async def inspect(
        self,
        services: DispositionServices,
        user: User,
        organization_id: uuid.UUID,
        operation_id: uuid.UUID,
    ) -> OperationInspection:
        """Request journal status and a fresh scan on the current authenticated SID."""
        row = await sync_to_async(DispositionService.authorized)(
            user, organization_id, operation_id
        )
        result = OperationInspection(
            **self._summary(row),
            evidence={
                "status": "unknown",
                "execution_finished": False,
                "diagnostic": "Runner offline or unavailable; actions disabled",
            },
            permitted_actions=[],
            review_message=(
                "The runner is unavailable. Restore its connection, then check again."
            ),
        )
        if not row.runner.is_online or not row.runner.sid:
            return result
        # Any failure of the round trip or the recheck leaves the offline answer
        # with every action disabled; the operation itself is never touched.
        try:
            evidence = await services.runner_transport.call_runner(
                row.runner,
                runner_events.OPERATION_INSPECT,
                row.identity,
                ack_timeout=60,
            )
            # Recheck connection binding after RPC: old SID responses cannot resolve.
            current = await sync_to_async(DispositionService.authorized)(
                user, organization_id, operation_id
            )
            if current.runner.sid != row.runner.sid:
                return result
            result["evidence"] = evidence
            result["permitted_actions"] = await sync_to_async(self.permitted_actions)(
                current, evidence, user, organization_id
            )
            result["review_message"] = self.review_message(
                evidence, result["permitted_actions"]
            )
        except Exception:
            logger.warning(
                "operation_inspection_failed",
                operation_id=str(operation_id),
                exc_info=True,
                secret_safe=True,
            )
        return result

    @staticmethod
    def review_message(evidence: Evidence, actions: list[OperationAction]) -> str:
        """Describe the permitted next step while keeping proof details separate."""
        if evidence.get("status") == "running":
            return "This operation is still running. Wait, then check again."
        if "SSH" in _terminal_error(evidence):
            message = (
                "The workspace is not reachable. Restore its connection before "
                "trying again."
            )
            if "acknowledge_interrupted" in actions:
                message += (
                    " Closing the interrupted operation only releases the block "
                    "and keeps existing resources."
                )
            return message
        if not actions:
            return (
                "The runner could not verify that this operation can be closed. "
                "Check its connection and see Details."
            )
        return _ACTION_MESSAGES[_next_action(actions)]

    async def act(
        self,
        services: DispositionServices,
        user: User,
        organization_id: uuid.UUID,
        operation_id: uuid.UUID,
        action: str,
    ) -> OperationReconciledOut | OperationRetriedOut | OperationReleasedOut:
        """Explicit reconciliation/retry/acknowledgment; never rerun create/build."""
        row = await sync_to_async(DispositionService.authorized)(
            user,
            organization_id,
            operation_id,
            admin=action == "acknowledge_interrupted",
        )
        inspected = await self.inspect(services, user, organization_id, operation_id)
        evidence = inspected["evidence"]
        if (
            action == "acknowledge_interrupted"
            and evidence.get("diagnostic_code") == "identity_not_recorded"
        ):
            evidence = await services.runner_transport.call_runner(
                row.runner,
                runner_events.OPERATION_SEAL,
                row.identity,
                ack_timeout=60,
            )
            if evidence.get("status") != "terminal":
                raise ConflictError("Runner could not seal delayed delivery identity")
        current = await sync_to_async(DispositionService.authorized)(
            user, organization_id, operation_id
        )
        if current.runner.sid != row.runner.sid or not current.runner.is_online:
            raise ConflictError("Runner session changed during inspection")
        if action == "reconcile":
            return await _reconcile(services, row, evidence)
        return await sync_to_async(dispose)(row, evidence, action)


def _retryable(state: DispositionState, evidence: Evidence) -> bool:
    """Tell whether a proven start/stop/remove failure may be retried."""
    return (
        evidence.get("event") == "workspace:error"
        and state.task_type in RETRY_PERMISSIONS
        and state.retry_count < _RETRY_LIMIT
    )


def _terminal_error(evidence: Evidence) -> str:
    """Return the error text of the journal's terminal result, if any."""
    result = evidence.get("result")
    error = result.get("error", "") if is_mapping(result) else ""
    return error if isinstance(error, str) else ""


def _next_action(actions: list[OperationAction]) -> OperationAction:
    """Pick the step the review message describes: close, retry, then apply."""
    for action in ("acknowledge_interrupted", "retry"):
        if action in actions:
            return action
    return "reconcile"


_ACTION_MESSAGES: dict[OperationAction, str] = {
    "acknowledge_interrupted": (
        "The operation has ended, but its result is uncertain. "
        "You can close it and keep existing resources."
    ),
    "retry": (
        "The runner confirmed that the operation failed. Apply its result or try again."
    ),
    "reconcile": (
        "The runner confirmed the result. Apply it to update the workspace status."
    ),
}


async def _reconcile(
    services: DispositionServices, row: DispositionState, evidence: Evidence
) -> OperationReconciledOut:
    """Apply the exact terminal journal outcome an operator chose to reconcile."""
    if (
        evidence.get("status") != "terminal"
        or not evidence.get("outcome_known")
        or not evidence.get("execution_finished")
    ):
        raise ConflictError("Exact terminal journal outcome unavailable")
    event = evidence.get("event")
    result = evidence.get("result")
    if not isinstance(event, str) or not is_mapping(result):
        raise ConflictError("Journal result could not resolve this operation")
    accepted = await sync_to_async(apply_result)(
        services, str(row.runner.id), event, result
    )
    if not accepted:
        raise ConflictError("Journal result could not resolve this operation")
    return OperationReconciledOut(operation_id=str(row.operation_id), reconciled=True)

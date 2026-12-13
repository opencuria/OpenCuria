"""Validate and reconcile runner lifecycle results through one service boundary."""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, TypeVar

from apps.runners.domain.image_results import BuildResult, CaptureResult
from apps.runners.repositories.lifecycle import INSPECTION_PHASES, LIFECYCLE_TYPES
from apps.runners.repositories.operation_results import (
    OperationResultRepository,
    OperationResultState,
)
from common.generated import realtime_frontend as frontend_events

from .runner_diagnostics import failure_message

P = TypeVar("P")

#: The data of a runner's ``operation:result`` (identity plus event fields).
ResultData = Mapping[str, object]


class ResultFrontend(Protocol):
    """The frontend notifications a fenced result sends."""

    def forward_workspace_operation(
        self, workspace_id: str, active_operation: str | None
    ) -> None:
        """Announce the workspace's current blocking operation."""
        ...

    def forward_to_frontend(
        self, event: frontend_events.ServerEvent[P], data: P, workspace_id: str
    ) -> None:
        """Send a /frontend event to the workspace's clients."""
        ...


class ResultServices(Protocol):
    """The runner service graph results are applied to."""

    @property
    def frontend_bus(self) -> ResultFrontend:
        """The /frontend notification bus."""
        ...


def _built(data: ResultData, runner_id: str) -> BuildResult:
    """Return the report of ``image:built``."""
    return BuildResult(
        task_id=str(data.get("task_id")),
        build_job_id=str(data.get("build_job_id")),
        runner_id=runner_id,
        runner_ref=str(data.get("image_path") or ""),
        min_disk_size_gb=data.get("min_disk_size_gb"),
    )


def _build_failed(data: ResultData, runner_id: str) -> BuildResult:
    """Return the report of ``image:build_failed``."""
    return BuildResult(
        task_id=str(data.get("task_id")),
        build_job_id=str(data.get("build_job_id")),
        runner_id=runner_id,
        error=str(data.get("error", "")),
    )


def _captured(data: ResultData, runner_id: str) -> CaptureResult:
    """Return the report of ``image_instance:created``."""
    return CaptureResult(
        task_id=str(data.get("task_id")),
        workspace_id=str(data.get("workspace_id")),
        runner_id=runner_id,
        runner_ref=str(data.get("runner_ref") or ""),
        size_bytes=data.get("size_bytes", 0),
        min_disk_size_gb=data.get("min_disk_size_gb"),
    )


def _capture_failed(data: ResultData, runner_id: str) -> CaptureResult:
    """Return the report of ``image_instance:failed``."""
    return CaptureResult(
        task_id=str(data.get("task_id")),
        workspace_id=str(data.get("workspace_id")),
        runner_id=runner_id,
        error=str(data.get("error", "")),
    )


@dataclass(frozen=True)
class ResultRoute:
    """The domain handler of a result event and the commands that may send it."""

    domain: str
    method: str
    task_types: frozenset[str]
    #: Builds the handler's one typed report; without it the handler gets the
    #: data fields it names as keyword arguments.
    report: Callable[[ResultData, str], object] | None = None


RESULT_METHODS = {
    "workspace:created": ResultRoute(
        "workspace_results",
        "handle_workspace_created",
        frozenset({"create_workspace", "create_workspace_from_image_instance"}),
    ),
    "workspace:stopped": ResultRoute(
        "workspace_results", "handle_workspace_stopped", frozenset({"stop_workspace"})
    ),
    "workspace:resumed": ResultRoute(
        "workspace_results", "handle_workspace_resumed", frozenset({"resume_workspace"})
    ),
    "workspace:updated": ResultRoute(
        "workspace_results", "handle_workspace_updated", frozenset({"update_workspace"})
    ),
    "workspace:removed": ResultRoute(
        "workspace_results", "handle_workspace_removed", frozenset({"remove_workspace"})
    ),
    "workspace:credentials_injected": ResultRoute(
        "credential_sync",
        "handle_credentials_injected",
        frozenset({"inject_credentials"}),
    ),
    "workspace:error": ResultRoute(
        "workspace_results",
        "handle_workspace_error",
        frozenset(
            LIFECYCLE_TYPES - {"build_image", "delete_image", "create_image_instance"}
        ),
    ),
    "image:built": ResultRoute(
        "image_lifecycle", "handle_build_result", frozenset({"build_image"}), _built
    ),
    "image:build_failed": ResultRoute(
        "image_lifecycle",
        "handle_build_result",
        frozenset({"build_image"}),
        _build_failed,
    ),
    "image_instance:created": ResultRoute(
        "image_lifecycle",
        "handle_capture_result",
        frozenset({"create_image_instance"}),
        _captured,
    ),
    "image_instance:failed": ResultRoute(
        "image_lifecycle",
        "handle_capture_result",
        frozenset({"create_image_instance"}),
        _capture_failed,
    ),
    "image_instance:deleted": ResultRoute(
        "image_lifecycle", "handle_image_instance_deleted", frozenset({"delete_image"})
    ),
    "image_instance:delete_failed": ResultRoute(
        "image_lifecycle",
        "handle_image_instance_delete_failed",
        frozenset({"delete_image"}),
    ),
}
FAILURE_EVENTS = {
    "workspace:error",
    "image:build_failed",
    "image_instance:failed",
    "image_instance:delete_failed",
}
TERMINAL_STATUSES = {"completed", "failed"}

#: Runtime state a successful result proves; others report it themselves.
_OBSERVED_STATUS = {
    "workspace:created": "running",
    "workspace:resumed": "running",
    "workspace:updated": "running",
    "workspace:stopped": "stopped",
    "workspace:removed": "absent",
    "workspace:credentials_injected": "running",
}


def apply_result(
    service: ResultServices, runner_id: str, event: str, data: ResultData
) -> bool:
    """Reconcile an authenticated result atomically; return terminal ACK eligibility."""
    route = RESULT_METHODS.get(event)
    if route is None or not _well_formed(runner_id, data):
        return False
    with OperationResultRepository.locked(
        runner_id, str(data.get("operation_id"))
    ) as result:
        if result is None:
            return False
        state = result.state()
        if not _addressed(state, route, runner_id, data):
            return False
        if event in FAILURE_EVENTS:
            # Runner text is sanitized and generic; users see the coded meaning.
            data = {**data, "error": failure_message(data)}
        decision = _decide(service, result, state, event, data)
        if decision != "apply":
            return decision == "ack"
        result.mark_received()
        _dispatch(
            service, route, runner_id, {**data, "runner_ref": data.get("image_ref", "")}
        )
        status, _ = result.outcome()
        if status not in TERMINAL_STATUSES:
            return False
        result.record_runtime_observation(
            _OBSERVED_STATUS.get(event, _observed(data))
            if status == "completed"
            else _observed(data)
        )
        result.release_workspace()
        return True


def _observed(data: ResultData) -> str:
    """Return the runtime state the runner observed, or ``unknown``."""
    return str(data.get("observed_status") or "unknown")


def _well_formed(runner_id: str, data: ResultData) -> bool:
    """Tell whether the runner and operation ids are UUIDs."""
    try:
        uuid.UUID(str(runner_id))
        uuid.UUID(str(data.get("operation_id")))
    except (TypeError, ValueError, AttributeError):
        return False
    return True


def _addressed(
    state: OperationResultState, route: ResultRoute, runner_id: str, data: ResultData
) -> bool:
    """Tell whether the result names exactly this attempt of this command."""
    if str(state.runner_id) != runner_id or state.task_type not in route.task_types:
        return False
    if (
        data.get("task_id") != str(state.task_id)
        or data.get("attempt") != state.attempt
        or data.get("target") != state.target
        or data.get("runner_id") != runner_id
    ):
        return False
    return not state.workspace_id or data.get(
        "workspace_id", str(state.workspace_id)
    ) == str(state.workspace_id)


def _open(state: OperationResultState) -> bool:
    """Tell whether a command still awaits its outcome or its inspection."""
    return state.status not in TERMINAL_STATUSES or state.phase in INSPECTION_PHASES


def _fence_unknown_outcome(
    service: ResultServices,
    result: OperationResultRepository,
    state: OperationResultState,
    reason: str,
) -> None:
    """Fence a result whose runtime effect is unknown until inspection settles it."""
    if state.phase == "attention_required":
        # Replayed uncertainty cannot erase a proven repair requirement.
        return
    if state.status == "failed" and state.phase == "intervention":
        return
    result.intervene(reason)
    if state.workspace_id is None:
        return
    workspace_id = str(state.workspace_id)
    service.frontend_bus.forward_workspace_operation(workspace_id, None)
    service.frontend_bus.forward_to_frontend(
        frontend_events.WORKSPACE_ERROR,
        {"workspace_id": workspace_id, "task_id": str(state.task_id), "error": reason},
        workspace_id,
    )


def _decide(
    service: ResultServices,
    result: OperationResultRepository,
    state: OperationResultState,
    event: str,
    data: ResultData,
) -> Literal["ack", "reject", "apply"]:
    """Fence an unknown failure outcome, else settle it against terminal state."""
    if event in FAILURE_EVENTS and data.get("outcome_known") is False and _open(state):
        _fence_unknown_outcome(service, result, state, str(data["error"]))
        return "reject"
    return _settle_terminal(result, state, event, data)


def _settle_terminal(
    result: OperationResultRepository,
    state: OperationResultState,
    event: str,
    data: ResultData,
) -> Literal["ack", "reject", "apply"]:
    """Decide how a result meets its command's terminal and workspace state."""
    if state.status in TERMINAL_STATUSES:
        if state.status != "failed" or state.phase not in INSPECTION_PHASES:
            return "ack"
        # Backend delivery deadlines are not runner terminal outcomes.
        # Exact authenticated journal completion can still resolve the fence.
        if event in FAILURE_EVENTS and (
            not data.get("execution_finished") or not data.get("outcome_known")
        ):
            return "reject"
        if state.workspace_id and state.current_task_id != state.task_id:
            return "reject"
        result.reopen("building" if state.task_type == "build_image" else "capturing")
    if state.workspace_id and state.current_task_id != state.task_id:
        return "reject"
    return "apply"


def _dispatch(
    service: ResultServices, route: ResultRoute, runner_id: str, data: ResultData
) -> None:
    """Call the route's domain handler with its report or its named fields."""
    method = getattr(getattr(service, route.domain), route.method)
    if route.report is not None:
        method(route.report(data, runner_id))
        return
    parameters = inspect.signature(method).parameters
    method(
        **{
            key: value
            for key, value in {**data, "runner_id": runner_id}.items()
            if key in parameters
        }
    )

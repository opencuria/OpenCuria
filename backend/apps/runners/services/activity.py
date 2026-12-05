"""Present execution, unresolved outcomes and history as distinct activity states."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, TypedDict

from apps.runners.repositories.deletion import DeletionRequestView
from apps.runners.repositories.disposition import (
    ActivityRecords,
    CaptureRequestRecord,
    OperationRecord,
    RecreateRequestRecord,
)
from apps.runners.schemas.runners import RunnerActivityOut
from common.user_labels import workspace_title

OPERATION_TITLES = {
    "create_workspace": "Create workspace",
    "create_workspace_from_image_instance": "Create workspace",
    "stop_workspace": "Stop workspace",
    "resume_workspace": "Start workspace",
    "update_workspace": "Update workspace",
    "inject_credentials": "Sync credentials",
    "remove_workspace": "Delete workspace",
    "build_image": "Build image",
    "create_image_instance": "Save workspace as image",
    "delete_image_instance": "Delete image",
}
TERMINAL_PHASES = {"completed", "cancelled", "failed", "disposed", "result"}
# Connection interruptions recover automatically. Changed destructive approval
# and proven storage/record inconsistencies require an administrator's decision.
RECOVERY_PHASES = {"intervention", "intervention_required"}
ATTENTION_PHASES = {"reconfirmation_required", "attention_required"}


RECREATE_TITLES = {
    "reset": "Reset workspace",
    "update": "Update workspace",
    "capture": "Use saved image",
}

WorkflowKind = Literal["capture", "recreate", "deletion"]
ActivityState = Literal["attention", "active", "history"]


class WorkspaceOwner(TypedDict):
    """Who owns a workspace; other viewers see it by this label, not its name."""

    owner_id: str
    owner_label: str


@dataclass(frozen=True)
class ActivitySubjects:
    """What activity titles may name: workspace owners, image lines, the viewer."""

    owners: Mapping[str, WorkspaceOwner]
    image_names: Mapping[str, str]
    viewer_id: int | None = None


@dataclass(frozen=True)
class _Workflow:
    """One enclosing workflow and the execution children it groups."""

    id: str
    kind: WorkflowKind
    title: str
    target: str
    phase: str
    diagnostic: str
    created_at: datetime
    child_ids: list[uuid.UUID | str | None]
    resume_suppressed: bool = False
    replacement_started: bool = False


def _workflow_state(
    phase: str, *, blocked: bool, repair_blocked: bool
) -> ActivityState:
    """Classify a workflow from its own phase and its unresolved children."""
    if phase in ATTENTION_PHASES or repair_blocked:
        return "attention"
    if blocked or phase in RECOVERY_PHASES or phase not in TERMINAL_PHASES:
        return "active"
    return "history"


def _workflow_outcome(
    flow: _Workflow,
    state: ActivityState,
    *,
    blocked: bool,
    children: list[OperationRecord],
) -> str:
    """Name what happened to a workflow, as shown beside its state."""
    if state == "attention":
        return "blocked"
    if blocked or flow.phase in RECOVERY_PHASES:
        return "recovering"
    if flow.phase == "failed" and any(op["phase"] == "disposed" for op in children):
        return "resolved"
    return flow.phase if state == "history" else "in_progress"


def _operation_state(op: OperationRecord) -> ActivityState:
    """Classify a standalone operation that no workflow encloses."""
    if op["phase"] in ATTENTION_PHASES:
        return "attention"
    if ActivityService.unresolved(op):
        return "active"
    if op["phase"] in TERMINAL_PHASES or op["task__status"] in {"failed", "completed"}:
        return "history"
    return "active"


def _operation_outcome(op: OperationRecord, state: ActivityState) -> str:
    """Name what happened to a standalone operation."""
    if state == "attention":
        return "blocked"
    if ActivityService.unresolved(op):
        return "recovering"
    if op["phase"] == "disposed":
        return "resolved"
    return op["task__status"] if state == "history" else "in_progress"


@dataclass
class _Projection:
    """Group one runner's operations under their workflows, in one pass."""

    records: ActivityRecords
    subjects: ActivitySubjects
    operations: dict[str, OperationRecord] = field(init=False)
    grouped: set[str] = field(default_factory=set[str])
    activities: list[RunnerActivityOut] = field(default_factory=list[RunnerActivityOut])

    def __post_init__(self) -> None:
        """Index the runner's operations by task id."""
        self.operations = {str(op["task_id"]): op for op in self.records["operations"]}

    def workspace_target(self, workspace_id: uuid.UUID, name: str | None) -> str:
        """Name a workspace for its owner, otherwise by its owner label."""
        owner = self.subjects.owners.get(str(workspace_id))
        return workspace_title(
            name,
            owner_id=owner["owner_id"] if owner else None,
            owner=owner["owner_label"] if owner else None,
            viewer_id=self.subjects.viewer_id,
        )

    def add_workflow(self, flow: _Workflow) -> None:
        """Add a workflow whose children no longer appear on their own."""
        ids = {str(identity) for identity in flow.child_ids if identity}
        children = [op for identity, op in self.operations.items() if identity in ids]
        self.grouped.update(ids)
        blocked = [op for op in children if ActivityService.unresolved(op)]
        repair_blocked = [op for op in blocked if op["phase"] in ATTENTION_PHASES]
        state = _workflow_state(
            flow.phase, blocked=bool(blocked), repair_blocked=bool(repair_blocked)
        )
        outcome = _workflow_outcome(
            flow, state, blocked=bool(blocked), children=children
        )
        diagnostic = flow.diagnostic
        if repair_blocked:
            diagnostic = "\n".join(
                dict.fromkeys(op["task__error"] for op in repair_blocked)
            )
        if flow.resume_suppressed:
            diagnostic = (
                diagnostic + "\nAutomatic restart was skipped for this capture."
            ).strip()
        summary_title = (
            "Use saved image"
            if flow.replacement_started
            and (state == "attention" or outcome == "failed")
            else flow.title
        )
        self.activities.append(
            RunnerActivityOut(
                id=flow.id,
                kind=flow.kind,
                title=flow.title,
                target_name=flow.target or "Unnamed workspace",
                state=state,
                outcome=outcome,
                summary=ActivityService.summary(
                    summary_title,
                    state,
                    outcome,
                    "attention_required" if repair_blocked else flow.phase,
                ),
                diagnostic=diagnostic,
                operation_ids=[str(op["task_id"]) for op in blocked],
                created_at=flow.created_at,
            )
        )

    def add_captures_and_recreates(self) -> None:
        """Add captures with their replacements, then standalone recreations.

        A capture hands off to recreation in the same workspace-locked
        transaction. Its latest preceding capture is the enclosing workflow.
        """
        captures = self.records["capture_requests"]
        recreates_by_capture: dict[str, list[RecreateRequestRecord]] = {}
        standalone: list[RecreateRequestRecord] = []
        for recreate in self.records["recreate_requests"]:
            capture = _enclosing_capture(recreate, captures)
            if capture is None:
                standalone.append(recreate)
            else:
                recreates_by_capture.setdefault(str(capture["id"]), []).append(recreate)
        for request in captures:
            self.add_workflow(
                self._capture_workflow(
                    request, recreates_by_capture.get(str(request["id"]), [])
                )
            )
        for request in standalone:
            self.add_workflow(
                _Workflow(
                    id=str(request["id"]),
                    kind="recreate",
                    title=RECREATE_TITLES.get(request["reason"], "Recreate workspace"),
                    target=self.workspace_target(
                        request["workspace_id"], request["workspace__name"]
                    ),
                    phase=request["phase"],
                    diagnostic=request["diagnostic"],
                    created_at=request["created_at"],
                    child_ids=[request["child_id"]],
                )
            )

    def _capture_workflow(
        self, request: CaptureRequestRecord, recreates: list[RecreateRequestRecord]
    ) -> _Workflow:
        """Describe a capture by its latest replacement step, if one started."""
        current = (
            max(recreates, key=lambda item: item["created_at"]) if recreates else None
        )
        return _Workflow(
            id=str(request["id"]),
            kind="capture",
            title="Save workspace as image",
            target=self.workspace_target(
                request["workspace_id"], request["workspace__name"]
            ),
            phase=current["phase"] if current else request["phase"],
            diagnostic=current["diagnostic"] if current else request["diagnostic"],
            created_at=request["created_at"],
            child_ids=[
                request["child_id"],
                request["image__creating_task_id"],
                *(recreate["child_id"] for recreate in recreates),
            ],
            resume_suppressed=request["resume_suppressed"],
            replacement_started=bool(recreates),
        )

    def add_deletions(self) -> None:
        """Add image deletions with their approved and retried children."""
        for request in self.records["deletions"]:
            self.add_workflow(self._deletion_workflow(request))

    def _deletion_workflow(self, request: DeletionRequestView) -> _Workflow:
        """Describe one deletion request by the image it targets."""
        approval = request["approval"]
        target = next(
            (
                item["name"]
                for item in approval.get("images", [])
                if item["id"] == request["target_id"]
            ),
            self.subjects.image_names.get(request["target_id"], "Image"),
        )
        return _Workflow(
            id=request["id"],
            kind="deletion",
            title="Delete image",
            target=target,
            phase=request["phase"],
            diagnostic=request["diagnostic"],
            created_at=request["created_at"],
            child_ids=[
                *request["children"].values(),
                *approval.get("failed_children", []),
            ],
        )

    def add_standalone_operations(self) -> None:
        """Add the operations no workflow encloses."""
        for identity, op in self.operations.items():
            if identity not in self.grouped:
                self.activities.append(self._operation_activity(identity, op))

    def _operation_activity(
        self, identity: str, op: OperationRecord
    ) -> RunnerActivityOut:
        """Present one standalone operation."""
        state = _operation_state(op)
        outcome = _operation_outcome(op, state)
        title = OPERATION_TITLES.get(op["task__type"], "Workspace operation")
        workspace_id = op["task__workspace_id"]
        return RunnerActivityOut(
            id=identity,
            kind="operation",
            title=title,
            target_name=self.workspace_target(workspace_id, op["task__workspace__name"])
            if workspace_id
            else self.subjects.image_names.get(op["target"], "Image"),
            state=state,
            outcome=outcome,
            summary=ActivityService.summary(title, state, outcome, op["phase"]),
            diagnostic=op["task__error"],
            operation_ids=[identity] if ActivityService.unresolved(op) else [],
            created_at=op["created_at"],
        )


def _enclosing_capture(
    recreate: RecreateRequestRecord, captures: Iterable[CaptureRequestRecord]
) -> CaptureRequestRecord | None:
    """Return the latest capture of the same workspace a recreation replaces."""
    if recreate["reason"] != "capture":
        return None
    preceding = [
        capture
        for capture in captures
        if capture["workspace_id"] == recreate["workspace_id"]
        and capture["created_at"] <= recreate["created_at"]
    ]
    return max(preceding, key=lambda item: item["created_at"]) if preceding else None


class ActivityService:
    """Project existing workflow facts; never resolve or release an operation."""

    @staticmethod
    def project(
        records: ActivityRecords, subjects: ActivitySubjects
    ) -> list[RunnerActivityOut]:
        """Group children under their workflow and retain closed failures in history.

        Workspaces are named only for their owner (``subjects.viewer_id``);
        everyone else sees them by owner label, since workspace names are private.
        """
        projection = _Projection(records, subjects)
        projection.add_captures_and_recreates()
        projection.add_deletions()
        projection.add_standalone_operations()
        return sorted(
            projection.activities,
            key=lambda activity: activity.created_at,
            reverse=True,
        )

    @staticmethod
    def unresolved(operation: OperationRecord) -> bool:
        """Tell whether an interrupted attempt stays active until proof closes it."""
        return operation["phase"] != "disposed" and (
            operation["phase"] in RECOVERY_PHASES | ATTENTION_PHASES
            or (
                operation["task__status"] == "failed"
                and operation["task__workspace__current_task_id"]
                == operation["task_id"]
            )
        )

    @staticmethod
    def summary(title: str, state: str, outcome: str, phase: str) -> str:
        """Explain the next decision without exposing transport or locking terms."""
        fixed = _PHASE_SUMMARIES.get(phase) or (
            _RECOVERING_SUMMARY if outcome == "recovering" else None
        )
        if fixed:
            return fixed
        if state == "attention":
            return (
                f"{title} could not be confirmed. "
                "Check the current status before making further changes."
            )
        by_outcome = _OUTCOME_SUMMARIES.get(outcome)
        if by_outcome:
            return by_outcome(title)
        if state == "history":
            return f"{title} completed."
        if phase.startswith("waiting"):
            return "Waiting for the runner or dependent resources."
        return f"{title} is in progress."


#: Phases whose next decision does not depend on the operation.
_PHASE_SUMMARIES = {
    "reconfirmation_required": (
        "Dependencies changed. Review the deletion before continuing."
    ),
    "attention_required": (
        "Storage or resource records need administrator repair. "
        "See details; OpenCuria will check again automatically."
    ),
}
_RECOVERING_SUMMARY = (
    "OpenCuria is checking the interrupted operation automatically. "
    "Recovery continues when the runner is connected and can verify "
    "its resources."
)
#: Closed outcomes, worded for the operation title.
_OUTCOME_SUMMARIES: dict[str, Callable[[str], str]] = {
    "resolved": lambda _title: (
        "Interrupted operation closed. Existing resources were kept."
    ),
    "failed": lambda title: (
        f"{title} failed. This operation is no longer blocking changes."
    ),
    "cancelled": lambda _title: "Cancelled. Existing resources were kept.",
}

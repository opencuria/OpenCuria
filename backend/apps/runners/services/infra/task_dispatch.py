"""Publish and deliver reserved workspace tasks."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async

from common.workspace_lifecycle import WorkspaceOperation

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Task, Workspace
    from apps.runners.repositories.lifecycle import TaskRepository
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.infra.frontend_bus import FrontendBusService
    from apps.runners.services.ports import LifecycleEvent, RunnerTransport


@dataclass(frozen=True)
class WorkspaceDispatch:
    """A reserved workspace task, the operation it blocks and its runner command."""

    runner: Runner
    event: LifecycleEvent
    payload: Mapping[str, object]
    task: Task
    workspace: Workspace
    operation: WorkspaceOperation | None


class TaskDispatchService:
    """Workspace task dispatch helpers with explicitly supplied collaborators."""

    def __init__(
        self,
        *,
        tasks: type[TaskRepository],
        workspaces: type[WorkspaceRepository],
        frontend_bus: FrontendBusService,
        runner_transport: RunnerTransport,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.tasks = tasks
        self.workspaces = workspaces
        self.frontend_bus = frontend_bus
        self.runner_transport = runner_transport

    async def dispatch_workspace_task(self, dispatch: WorkspaceDispatch) -> None:
        """Broadcast the reserved operation and deliver its durable command."""
        if dispatch.operation is not None:
            dispatch.workspace.active_operation = dispatch.operation
            self.frontend_bus.forward_workspace_operation(
                str(dispatch.workspace.id), dispatch.operation
            )
        await self.runner_transport.emit_to_runner(
            dispatch.runner, dispatch.event, dispatch.payload
        )
        await sync_to_async(self.tasks.mark_in_progress)(dispatch.task)

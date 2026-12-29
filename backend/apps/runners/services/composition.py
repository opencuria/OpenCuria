"""Compose the runner domain services for one process.

Domain services own their behavior and mutable state. Adapters (REST,
Socket.IO, MCP, harness) call the owning service directly, e.g.
``get_runner_service().workspace_lifecycle.stop_workspace(...)``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from common.realtime import get_sio_server

from .domains.credential_sync import CredentialSyncService
from .domains.desktop_events import DesktopEventsService
from .domains.desktop_sessions import DesktopSessionsService
from .domains.file_transfer import FileTransferService
from .domains.git_operations import GitOperationsService
from .domains.heartbeat_reconciler import HeartbeatReconcilerService
from .domains.image_lifecycle import ImageLifecycleService
from .domains.process_manager import ProcessManagerService
from .domains.process_rpc import ProcessRpc
from .domains.process_state import ProcessStateService
from .domains.runner_lifecycle import RunnerLifecycleService
from .domains.runner_updates import RunnerUpdateService
from .domains.stream_transport import StreamTransportService
from .domains.terminal_sessions import TerminalSessionsService
from .domains.workspace_access import WorkspaceAccessService
from .domains.workspace_lifecycle import (
    WorkspaceLifecycleService,
    workspace_operation_label,
)
from .domains.workspace_provisioning import WorkspaceProvisioningService
from .domains.workspace_results import WorkspaceResultService
from .infra.context import RunnerInfra
from .infra.frontend_bus import FrontendBusService
from .infra.harness_gateway import get_harness_gateway
from .infra.ownership import OwnershipService
from .infra.preview_hosts import PreviewHosts
from .infra.rpc_registry import RpcRegistryService
from .infra.runner_links import RunnerLinks
from .infra.runner_transport import RunnerTransportService
from .infra.session_store import SessionStoreService
from .infra.task_dispatch import TaskDispatchService
from .operation_results import apply_result
from .ports import CredentialResolver, HarnessGateway, RunnerRepositories
from .previews import PreviewRegistry
from .session_state import InteractiveSessionState

if TYPE_CHECKING:
    import socketio


class RunnerService:
    """Composition root wiring the independently testable runner services."""

    def __init__(
        self,
        sio_server: socketio.AsyncServer | None = None,
        *,
        credential_resolver: CredentialResolver | None = None,
        harness_gateway: HarnessGateway | None = None,
        repositories: RunnerRepositories | None = None,
    ) -> None:
        """Wire explicit service dependencies without shared mutable class state."""
        repositories = repositories or RunnerRepositories()
        self._harness_gateway = harness_gateway
        state = InteractiveSessionState()
        self.runners = repositories.runners
        self.runner_metrics = repositories.runner_metrics
        self.workspaces = repositories.workspaces
        self.tasks = repositories.tasks
        self.image_instances = repositories.image_instances
        self.image_definitions = repositories.image_definitions
        self.build_jobs = repositories.build_jobs
        self.processes = repositories.processes

        self.frontend_bus = FrontendBusService(
            workspaces=repositories.workspaces,
        )
        self.ownership = OwnershipService(
            workspaces=repositories.workspaces,
            state=state,
            operation_label=workspace_operation_label,
        )
        self.rpc_registry = RpcRegistryService()
        self.runner_transport = RunnerTransportService(
            runners=repositories.runners,
            harness=self._harness,
            ownership=self.ownership,
            validate_file_chunk=FileTransferService.validate_runner_file_chunk,
            sio_server=sio_server,
        )
        self.runner_links = RunnerLinks(
            runners=repositories.runners,
            acknowledge=self.runner_transport.confirm_replies,
        )
        self.session_store = SessionStoreService(
            state=state,
        )
        infra = RunnerInfra(
            frontend_bus=self.frontend_bus,
            ownership=self.ownership,
            runner_transport=self.runner_transport,
            runner_links=self.runner_links,
            rpc_registry=self.rpc_registry,
            session_store=self.session_store,
            preview_hosts=PreviewHosts(),
            state=state,
            harness=self._harness,
        )
        self.task_dispatch = TaskDispatchService(
            tasks=repositories.tasks,
            workspaces=repositories.workspaces,
            frontend_bus=self.frontend_bus,
            runner_transport=self.runner_transport,
        )
        self.credential_sync = CredentialSyncService(
            repositories,
            infra,
            apply_operation_result=self.apply_operation_result,
            credential_resolver=credential_resolver,
        )
        self.image_lifecycle = ImageLifecycleService(
            repositories,
            frontend_bus=self.frontend_bus,
            harness=self._harness,
            runner_transport=self.runner_transport,
        )
        self.process_rpc = ProcessRpc(infra)
        self.process_state = ProcessStateService(
            repositories, infra, rpc=self.process_rpc
        )
        self.previews = PreviewRegistry(processes=repositories.processes)
        self.process_manager = ProcessManagerService(
            repositories,
            infra,
            rpc=self.process_rpc,
            state=self.process_state,
            previews=self.previews,
        )
        self.stream_transport = StreamTransportService(
            workspaces=repositories.workspaces,
            harness=self._harness,
            ownership=self.ownership,
            runner_transport=self.runner_transport,
        )
        self.workspace_lifecycle = WorkspaceLifecycleService(
            repositories,
            infra,
            credential_sync=self.credential_sync,
            process_state=self.process_state,
            task_dispatch=self.task_dispatch,
        )
        self.workspace_provisioning = WorkspaceProvisioningService(
            image_instances=repositories.image_instances,
            credential_sync=self.credential_sync,
            frontend_bus=self.frontend_bus,
            task_dispatch=self.task_dispatch,
        )
        self.workspace_results = WorkspaceResultService(
            repositories,
            infra,
            process_state=self.process_state,
        )
        self.file_transfer = FileTransferService(
            infra,
            workspaces=repositories.workspaces,
            workspace_lifecycle=self.workspace_lifecycle,
        )
        self.git_operations = GitOperationsService(
            infra,
            workspaces=repositories.workspaces,
            workspace_lifecycle=self.workspace_lifecycle,
        )
        self.runner_updates = RunnerUpdateService(repositories, infra)
        self.runner_lifecycle = RunnerLifecycleService(
            repositories, infra, runner_updates=self.runner_updates
        )
        self.workspace_access = WorkspaceAccessService(
            workspaces=repositories.workspaces,
            runner_lifecycle=self.runner_lifecycle,
        )
        self.heartbeat_reconciler = HeartbeatReconcilerService(
            repositories,
            infra,
            process_state=self.process_state,
            runner_lifecycle=self.runner_lifecycle,
            workspace_lifecycle=self.workspace_lifecycle,
        )
        self.terminal_sessions = TerminalSessionsService(
            repositories,
            ownership=self.ownership,
            runner_transport=self.runner_transport,
            runner_links=self.runner_links,
            workspace_access=self.workspace_access,
        )
        self.desktop_sessions = DesktopSessionsService(
            repositories,
            infra,
            desktop_action=self._desktop_action,
            workspace_access=self.workspace_access,
        )
        self.desktop_events = DesktopEventsService(repositories, infra)

    def _harness(self) -> HarnessGateway:
        """Resolve the injected or registered harness integration."""
        return self._harness_gateway or get_harness_gateway()

    async def _desktop_action(
        self, workspace_id: str, action: str, args: dict[str, object]
    ) -> dict[str, object]:
        """Adapt the harness desktop integration at the composition boundary."""
        return await self._harness().desktop_action(self, workspace_id, action, args)

    def apply_operation_result(
        self, runner_id: str, event: str, data: dict[str, object]
    ) -> bool:
        """Coordinate journal-result validation and domain result handlers."""
        return apply_result(self, runner_id, event, data)


@dataclass
class _ProcessRoot:
    """The composition root of this process, created on first use."""

    service: RunnerService | None = None


_root = _ProcessRoot()


def get_runner_service() -> RunnerService:
    """Return the application composition root for the current process."""
    if _root.service is None:
        _root.service = RunnerService(sio_server=get_sio_server())
    return _root.service

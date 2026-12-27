"""The harness service of this process.

Every process submits live operations as durable commands through the remote
facade, the execution workers too: an agent's tool or a due task may concern a
run of another worker, and only the active worker admits runs.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from apps.harness.access.runner_accessor import (
    RunnerWorkspaceAccessor,
    create_harness_accessor,
)
from apps.harness.execution.commands import RemoteHarnessService
from apps.harness.services import HarnessService
from apps.runners.services.composition import get_runner_service

#: What adapters drive: the remote facade, in tests also the live service.
HarnessFacade = HarnessService | RemoteHarnessService


@dataclass
class _ProcessService:
    """The harness service installed in this process (None until first use)."""

    service: HarnessFacade | None = None


_process = _ProcessService()


def create_default_harness_service() -> HarnessService:
    """Build the production service with runner-backed workspace access.

    Only an execution worker drives it. Everyone else goes through the remote
    facade and persists commands instead of creating local tasks.
    """
    runner_service = get_runner_service()

    async def accessor_factory(workspace_id: str) -> RunnerWorkspaceAccessor:
        return await create_harness_accessor(runner_service, workspace_id)

    async def process_cleanup(
        workspace_id: uuid.UUID, session_id: uuid.UUID, *, reason: str = ""
    ) -> None:
        await runner_service.process_manager.stop_session_processes(
            workspace_id, session_id, reason=reason or "run_finished"
        )

    return HarnessService(
        accessor_factory=accessor_factory, process_cleanup=process_cleanup
    )


def get_harness_service() -> HarnessFacade:
    """Resolve this process's command submission."""
    if _process.service is None:
        _process.service = RemoteHarnessService(create_default_harness_service())
    return _process.service


def configure_execution_service(service: HarnessService) -> RemoteHarnessService:
    """Let the execution process read through its live service.

    Returns the facade for the operations it requests itself.
    """
    if _process.service is not None:
        raise RuntimeError("Harness service already configured in this process")
    facade = RemoteHarnessService(service)
    _process.service = facade
    return facade

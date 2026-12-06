"""The harness service of this process.

API processes submit live operations as durable commands through the remote
facade; only the independent execution process installs the live service.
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

#: What adapters drive: the live service or the API process's remote facade.
HarnessFacade = HarnessService | RemoteHarnessService


@dataclass
class _ProcessService:
    """The harness service installed in this process (None until first use)."""

    service: HarnessFacade | None = None


_process = _ProcessService()


def create_default_harness_service() -> HarnessService:
    """Build the production service with runner-backed workspace access.

    Only the execution process installs this live service. API adapters use
    the remote facade and persist commands instead of creating local tasks.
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
    """Resolve API command submission or the explicitly installed execution owner."""
    if _process.service is None:
        _process.service = RemoteHarnessService(create_default_harness_service())
    return _process.service


def configure_execution_service(service: HarnessService) -> None:
    """Install live orchestration only in the independent execution process."""
    if _process.service is not None and _process.service is not service:
        raise RuntimeError("Harness service already configured in this process")
    _process.service = service

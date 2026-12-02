"""The harness service of this process.

API processes submit live operations as durable commands through the remote
facade; only the independent execution process installs the live service.
"""

from __future__ import annotations

import uuid
from typing import Any

from apps.harness.access.runner_accessor import create_harness_accessor
from apps.harness.harness_service import HarnessService
from apps.runners.services import get_runner_service

from .commands import RemoteHarnessService

_default_harness_service: HarnessService | RemoteHarnessService | None = None


def create_default_harness_service() -> HarnessService:
    """Build the production service with runner-backed workspace access.

    Only the execution process installs this live service. API adapters use
    the remote facade and persist commands instead of creating local tasks.
    """
    runner_service = get_runner_service()

    async def accessor_factory(workspace_id: str) -> Any:
        return await create_harness_accessor(runner_service, workspace_id)

    async def process_cleanup(
        workspace_id: uuid.UUID, session_id: uuid.UUID, *, reason: str = ""
    ) -> Any:
        return await runner_service.process_manager.stop_session_processes(
            workspace_id, session_id, reason=reason or "run_finished"
        )

    return HarnessService(
        accessor_factory=accessor_factory, process_cleanup=process_cleanup
    )


def get_harness_service() -> HarnessService | RemoteHarnessService:
    """Resolve API command submission or the explicitly installed execution owner."""
    global _default_harness_service
    if _default_harness_service is None:
        _default_harness_service = RemoteHarnessService(
            create_default_harness_service()
        )
    return _default_harness_service


def configure_execution_service(service: HarnessService) -> None:
    """Install live orchestration only in the independent execution process."""
    global _default_harness_service
    if _default_harness_service is not None and _default_harness_service is not service:
        raise RuntimeError("Harness service already configured in this process")
    _default_harness_service = service


def reset_default_harness_service() -> None:
    """Drop the process singleton (tests)."""
    global _default_harness_service
    _default_harness_service = None

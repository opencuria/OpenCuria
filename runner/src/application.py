"""Runner composition root; transport does not own persistence or effect wiring."""

from __future__ import annotations

import asyncio
import uuid

import structlog

from src.generated import realtime_runner as protocol
from src.services.control_files import ControlFiles
from src.services.operation_journal import Journal
from src.services.runner_identity import load_lease_epoch
from src.versions import runner_version

from .config import RunnerSettings
from .interfaces.websocket.client import BackendClient
from .interfaces.websocket.interface import WebSocketInterface
from .operations.commands import LifecycleCommands
from .operations.control import Reachability, RunnerControl
from .operations.evidence import WorkspaceEvidence
from .operations.executor import OperationExecutor
from .service import WorkspaceService

logger = structlog.get_logger(__name__)

#: Longest pause, in seconds, between two attempts to make the host ready.
_LONGEST_PAUSE = 30.0


class RunnerApplication:
    """Own persistent execution and adapter lifetimes independently of transport."""

    def __init__(
        self,
        service: WorkspaceService,
        settings: RunnerSettings,
        *,
        publish: protocol.RunnerToBackendEventEmitter | None = None,
    ) -> None:
        sio = BackendClient()
        journal = Journal(settings.state_dir, defer_recovery=True)
        try:
            evidence = WorkspaceEvidence(service, journal)
            configure = getattr(service, "configure_operation_persistence", None)
            if configure is not None:
                configure(
                    journal,
                    checkpoint=evidence.checkpoint,
                    scrub_proof=evidence.scrub_proof,
                )
            publisher = publish or sio.emit
            commands = LifecycleCommands(service, evidence, publisher)
            operations = OperationExecutor(
                journal,
                commands,
                publisher,
                observer=service,
                is_connected=lambda: sio.connected,
            )
            # Leases outlive this process, its observations do not.
            configure_state = getattr(service, "configure_state", None)
            if configure_state is not None:
                configure_state(
                    settings.state_dir, load_lease_epoch(settings.state_dir)
                )
            interface = WebSocketInterface(
                service,
                settings,
                operations,
                sio=sio,
                inventory_epoch=str(uuid.uuid4()),
            )
            self.evidence = evidence
            self.journal = journal
            self.operations = operations
            self.interface = interface
            self._service = service
            #: Why the host is not ready yet, until it is.
            self._host_trouble: str | None = "The host is being prepared"
            self._control = RunnerControl(
                ControlFiles(settings.state_dir),
                operations,
                version=str(runner_version()),
                reachability=self._reachability,
            )
            self._control_task: asyncio.Task[None] | None = None
        except BaseException:
            journal.close()
            raise

    async def start(self) -> None:
        """Run until cancelled; the installer can follow from the first moment."""
        self._control_task = asyncio.create_task(self._control.run())
        await self._prepare_host()
        await self.interface.start()

    async def _prepare_host(self) -> None:
        """Wait until libvirt is there: after a boot it may take a while.

        A runner that ended instead would only be started again, and again.
        """
        pause = 1.0
        while not await self._is_host_ready():
            await asyncio.sleep(pause)
            pause = min(pause * 2, _LONGEST_PAUSE)

    async def _is_host_ready(self) -> bool:
        try:
            await self._service.prepare_host()
        except Exception as exc:
            logger.exception("runner_host_not_ready")
            self._host_trouble = f"The host is not ready: {type(exc).__name__}"
            return False
        self._host_trouble = None
        return True

    def _reachability(self) -> Reachability:
        """Return whether the backend knows this process, for the installer."""
        if self._host_trouble is not None:
            return Reachability(connected=False, error=self._host_trouble)
        return self.interface.reachability

    async def stop(self) -> None:
        """Drain effects and adapter tasks before releasing the journal writer lock."""
        try:
            await self.interface.stop()
        finally:
            if self._control_task is not None:
                self._control_task.cancel()
            await self.journal.call(self.journal.close)

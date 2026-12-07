"""A scripted guest for background processes and services wired to it."""

from __future__ import annotations

import tempfile
import uuid
from typing import Any
from unittest.mock import AsyncMock

from typing_extensions import override

from src.config import RunnerSettings
from src.models import WorkspaceInfo
from src.runtime.base import GuestCommand, RuntimeStatus
from src.service import WorkspaceService
from src.services.sessions.background.guest import (
    BACKGROUND_PROCESS_DIR,
    BackgroundLaunch,
)
from tests.support.runtime import FakeRuntime


class BackgroundRuntime(FakeRuntime):
    """Fake runtime simulating detached processes without a VM."""

    def __init__(self) -> None:
        self.commands = AsyncMock(side_effect=self._dispatch)
        self.calls: list[GuestCommand] = []
        self.killed: list[str] = []
        self.alive: dict[int, bool] = {}
        self.exit_codes: dict[str, int | None] = {}
        self.next_pid = 100
        self.last_start_shell = ""
        self.ignore_term = False

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        return await self.commands(instance_id, command)

    async def _dispatch(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        self.calls.append(command)
        argv = command.argv
        shell = argv[-1] if argv else ""
        # The start wrapper embeds the user's command, so it is matched first.
        starts = "setsid bash -c" in shell and "echo $!" in shell
        if starts or shell.startswith("kill -0 "):
            return self._shell(shell)
        if argv[:1] == ["cat"]:
            return self._exit_file(argv[1])
        if "kill -KILL" in shell or "kill -TERM" in shell:
            return self._signal(shell)
        return (0, "")

    def _shell(self, shell: str) -> tuple[int, str]:
        """Answer the start wrapper (setsid + echo $!) and liveness probes."""
        if "setsid bash -c" in shell and "echo $!" in shell:
            self.last_start_shell = shell
            pid = self.next_pid
            self.next_pid += 1
            self.alive[pid] = True
            return (0, f"{pid}\n")
        if shell.startswith("kill -0 "):
            pid = int(shell.split()[2])
            return (0, "") if self.alive.get(pid, False) else (1, "")
        return (0, "")

    def _exit_file(self, exit_path: str) -> tuple[int, str]:
        """Answer ``cat <exitfile>`` from the recorded exit codes."""
        code = self.exit_codes.get(exit_path.split("/")[-1].replace(".exit", ""))
        if code is None:
            return (1, "No such file")
        return (0, f"{code}\n")

    def _signal(self, shell: str) -> tuple[int, str]:
        """TERM is graceful (ignored when asked, so the service escalates)."""
        self.killed.append(shell)
        if "kill -KILL" in shell or not self.ignore_term:
            for pid in list(self.alive):
                if str(pid) in shell:
                    self.alive[pid] = False
        return (0, "")

    @override
    async def get_workspace_status(self, instance_id: str) -> RuntimeStatus:
        return RuntimeStatus(instance_id=instance_id, status="running")

    @override
    async def remove_workspace(self, instance_id: str) -> None:
        return None

    @override
    async def stop_workspace(self, instance_id: str) -> None:
        return None


def service_with_workspace(
    runtime: BackgroundRuntime | None = None,
) -> tuple[WorkspaceService, BackgroundRuntime, uuid.UUID]:
    runtime = runtime or BackgroundRuntime()
    state_dir = tempfile.mkdtemp()
    service = WorkspaceService(
        runtime=runtime,
        settings=RunnerSettings(state_dir=state_dir),
    )
    service.configure_desktop_leases(state_dir, "background-test-epoch")
    workspace_id = uuid.uuid4()
    service.registry._cache[workspace_id] = WorkspaceInfo(
        workspace_id=workspace_id,
        instance_id="instance-1",
        status="running",
    )
    return service, runtime, workspace_id


async def start_process(
    service: WorkspaceService,
    workspace_id: uuid.UUID,
    process_id: str,
    command: str,
    **kwargs: Any,
) -> dict[str, Any]:
    """Supply the same explicit paths as the backend's process RPC."""
    launch = BackgroundLaunch(
        process_id=process_id,
        command=command,
        log_path=kwargs.pop("log_path", f"{BACKGROUND_PROCESS_DIR}/{process_id}.log"),
        exit_path=kwargs.pop(
            "exit_path", f"{BACKGROUND_PROCESS_DIR}/{process_id}.exit"
        ),
        **kwargs,
    )
    return await service.background.start_background_process(workspace_id, launch)

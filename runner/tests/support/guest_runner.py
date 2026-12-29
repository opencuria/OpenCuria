"""The runner as systemd starts it, with one guest that is this host.

The backend's tests start it, and also the one of an earlier release
(``backend/tests/project/test_mixed_versions.py``). What they rely on therefore stays
within a major version: ``TEST_GUEST`` is the workspace of the guest and
``TEST_GUEST_ROOT`` where it keeps its processes and the configuration of its agents,
a short path, because sockets are in there. Its terminals run ``COUNTER``.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

from typing_extensions import override

from src import main
from src.config import RunnerSettings
from src.runtime import guest_paths
from src.runtime.base import (
    GuestCommand,
    RuntimeInventory,
    RuntimeStatus,
    RuntimeWorkspaceInfo,
)
from src.services.sessions.terminals.manager import TerminalManager
from tests.support.streams import ManagedProcessRuntime

#: Numbers the lines it reads: only one that lives on counts on.
COUNTER = """stty -echo -onlcr; n=0; echo ready
while read -r line; do n=$((n+1)); echo "$n $line"; done"""
_ROOT = Path(os.environ["TEST_GUEST_ROOT"])


class _Host(ManagedProcessRuntime):
    """A host whose only guest holds processes and nothing else."""

    def __init__(self, settings: RunnerSettings) -> None:
        del settings
        super().__init__()
        self.config_root = str(_ROOT / "agents")

    @override
    async def prepare_host(self) -> None:
        """There is nothing to prepare."""

    @override
    async def list_workspaces(self) -> list[RuntimeWorkspaceInfo]:
        return [RuntimeWorkspaceInfo(os.environ["TEST_GUEST"], "guest", "running")]

    @override
    async def get_workspace_status(self, instance_id: str) -> RuntimeStatus:
        return RuntimeStatus(instance_id, "running")

    @override
    async def inventory(self) -> RuntimeInventory:
        return RuntimeInventory(complete=True)

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        """Run what concerns the guest's processes; it is this host otherwise."""
        if not any(str(_ROOT) in argument for argument in command.argv):
            return 127, ""
        return await super()._run_command(instance_id, command)


if __name__ == "__main__":
    guest_paths.GUEST_CONTROL_ROOT = str(_ROOT / "processes")
    shell = ["bash", "-c", COUNTER]
    patch.object(TerminalManager, "_shell", lambda _: shell).start()
    main.QemuRuntime = _Host
    main.main()

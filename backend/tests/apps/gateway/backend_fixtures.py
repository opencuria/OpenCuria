"""Doubles of the runners and a workspace for the gateway's backend service."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable
from types import SimpleNamespace
from typing import TypeVar

from typing_extensions import override

from apps.harness.access.base import ExecResult, WorkspaceByteStream
from apps.runners.repositories.workspaces import WorkspaceLaunchState
from common.workspace_sharing import WorkspaceAccess

T = TypeVar("T")


async def ready(value: T) -> T:
    """Return *value* as an awaitable (fakes of awaitable-returning methods)."""
    return value


SS = """\
LISTEN 0 511 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=800,fd=3))
LISTEN 0 511 *:3000 *:* users:(("node",pid=1201,fd=19))
"""


def listening(session_pids: str, sockets: str = SS) -> str:
    return f"{sockets}--opencuria-sessions--\n{session_pids}"


ALIVE = listening("1200 1200\n1201 1200\n800 800\n")
STARTING = listening("1200 1200\n800 800\n", sockets="")
DEAD = listening("800 800\n", sockets="")


def process(
    name="api", *, kind="persistent", status="running", pid: int | None = 1200
) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        name=name,
        kind=kind,
        status=status,
        pid=pid,
        exit_code=None,
        log_path="/workspace/.opencuria/processes/p.log",
    )


class FakeRunners:
    """The runner service as the backend service uses it.

    *access* is what the grant's user may do in the workspace (None: nothing).
    """

    def __init__(
        self,
        *processes,
        status="running",
        access: WorkspaceAccess | None = WorkspaceAccess.OWNER,
    ):
        self.processes = list(processes)
        self.state = WorkspaceLaunchState(status, None, "online", True, None)
        self.access = access
        self.access_checks: list[tuple[int, uuid.UUID, uuid.UUID, WorkspaceAccess]] = []
        self.resumed: list[uuid.UUID] = []
        self.restarted: list[uuid.UUID] = []
        self.touched: list[uuid.UUID] = []
        # The backend reaches several runner domain services; one fake serves all.
        self.workspace_access = self.workspace_lifecycle = self
        self.process_manager = self

    def has_active_access(
        self,
        user_id: int,
        workspace_id: uuid.UUID,
        /,
        *,
        organization_id: uuid.UUID,
        access: WorkspaceAccess,
    ) -> bool:
        self.access_checks.append((user_id, workspace_id, organization_id, access))
        return self.access is not None and self.access.allows(access)

    def get_workspace_launch_state(self, workspace_id):
        return self.state

    async def resume_workspace(self, workspace_id):
        self.resumed.append(workspace_id)
        self.state = self.state._replace(status="running")

    async def list_processes(self, workspace_id, *, kinds=None, live=True, **_):
        return [p for p in self.processes if kinds is None or p.kind in kinds]

    def stored_processes(self, workspace_id, *, kinds):
        return [p for p in self.processes if p.kind in kinds]

    async def get_process(self, workspace_id, process_id, **_):
        return next(p for p in self.processes if p.id == process_id)

    async def restart_process(self, workspace_id, process_id, **_):
        found = await self.get_process(workspace_id, process_id)
        found.status, found.pid = "running", 1200
        self.restarted.append(process_id)
        return found

    async def touch_workspace_activity(self, workspace_id, **_):
        self.touched.append(workspace_id)


class FakeWorkspace:
    """Accessor double: answers the listening-ports probe from a script."""

    def __init__(self, *outputs: str) -> None:
        self.outputs = list(outputs)
        self.probes = 0
        self.opened: list[tuple[str, int]] = []

    def exec_wait(
        self, command, workdir="/workspace", env=None, timeout=None
    ) -> Awaitable[ExecResult]:
        self.probes += 1
        output = self.outputs.pop(0) if len(self.outputs) > 1 else self.outputs[0]
        return ready(ExecResult(exit_code=0, stdout=output))

    def open_tcp(self, host, port, timeout=None) -> Awaitable[WorkspaceByteStream]:
        self.opened.append((host, port))
        return ready(IdleStream())


class IdleStream(WorkspaceByteStream):
    """A stream nobody writes to; *ended* once its peer closed it."""

    def __init__(self, *, direct: bool = False) -> None:
        super().__init__("ws", uuid.uuid4().hex)
        self._direct = direct
        self.ended = False

    @property
    @override
    def direct(self) -> bool:
        return self._direct

    @property
    @override
    def idle(self) -> bool:
        return not self.ended

    async def receive(self) -> bytes:
        return b""

    async def send(self, data: bytes) -> None:
        return None

    async def send_eof(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    async def wait_closed(self) -> int | None:
        return None

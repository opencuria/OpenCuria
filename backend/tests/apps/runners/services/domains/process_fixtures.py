"""Process rows and a scripted runner for the process service tests."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

from apps.runners.enums import ProcessStatus
from apps.runners.models.workspaces import WorkspaceProcess
from apps.runners.repositories.processes import NewProcess


def running_process(service, workspace, pid: int | None = 4242) -> WorkspaceProcess:
    """A running process row of *workspace*, with a confirmed pid unless None."""
    process = service.processes.create(
        NewProcess(
            process_id=uuid.uuid4(),
            workspace=workspace,
            command="sleep 60",
            workdir="/workspace",
            name=f"sleeper-{uuid.uuid4().hex[:6]}",
        )
    )
    if pid is not None:
        service.processes.update_status(process.id, status="running", pid=pid)
        process.refresh_from_db()
    return process


def process_definition(workspace, name: str = "configured") -> WorkspaceProcess:
    """A never-started persistent definition, as restored from an image."""
    return WorkspaceProcess.objects.create(
        workspace=workspace,
        name=name,
        command="python -m app",
        workdir="/app",
        status=ProcessStatus.EXITED,
        run_count=0,
    )


def runner_answers(service, workspace, sender=None, **answers):
    """Answer process RPCs per event name; a list answers successive calls."""
    sent: list[str] = []

    async def emit(runner, event, payload):
        name = event.removeprefix("harness:")
        sent.append(name)
        answer = answers.get(name)
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(payload)
        if answer is None:
            return
        assert isinstance(answer, dict)
        service.process_rpc.handle_reply(
            f"{event}_result",
            {
                "request_id": payload["request_id"],
                "workspace_id": str(workspace.id),
                **answer,
            },
            runner_id=str((sender or runner).id),
        )

    service.runner_transport.emit_to_runner = AsyncMock(side_effect=emit)
    return sent

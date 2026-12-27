"""A runner process as far as lifecycle operations are concerned."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from pathlib import Path

from src.operations.commands import CommandResult
from src.operations.executor import OperationExecutor
from src.realtime import json_object
from src.runtime.json_values import JsonObject
from src.services.operation_journal import Journal

from .interface import command
from .waiting import eventually

BUILD = "task:build_image"
CAPTURE = "task:create_image_instance"
STOP = "task:stop_workspace"
_RESULTS = {
    BUILD: "image:built",
    CAPTURE: "image_instance:created",
    STOP: "workspace:stopped",
}
#: Belongs to a recipe and must never be stored.
SECRET = "NEVER-PERSIST-THIS-SCRIPT"


class OperationProcess:
    """One process: its executor, and commands that end when told to."""

    def __init__(self, state: Path) -> None:
        self.state = state
        self.started: list[str] = []
        self.sent: list[tuple[str, JsonObject]] = []
        #: Set for an operation that may end.
        self.ends: defaultdict[str, asyncio.Event] = defaultdict(asyncio.Event)
        self.journal = Journal(str(state), defer_recovery=True)
        self.executor = OperationExecutor(self.journal, self, self._emit)

    async def execute(self, event: str, data: JsonObject) -> CommandResult:
        self.started.append(data["operation_id"])
        await self.ends[data["operation_id"]].wait()
        return CommandResult(_RESULTS[event], {"workspace_id": data["workspace_id"]})

    async def _emit(self, event: object, payload: object) -> None:
        data = json_object(payload)
        assert data is not None
        self.sent.append((str(event), data))

    async def deliver(self, event: str, operation_id: str) -> None:
        """Hand over a command until it runs, waits or is answered."""
        delivery = asyncio.create_task(
            self.executor.execute(
                event,
                {**command(operation_id, f"at-{operation_id}"), "init_script": SECRET},
            )
        )
        await eventually(
            lambda: delivery.done() or operation_id in self.executor.running
        )
        delivery.cancel()

    async def heard_of(self) -> set[str]:
        """Return the operations whose heartbeat the backend gets now."""
        self.sent.clear()
        await self.executor.heartbeat()
        return {data["operation_id"] for _, data in self.sent}

    def let_end(self, *operation_ids: str) -> None:
        for operation_id in operation_ids:
            self.ends[operation_id].set()

    def told(self) -> list[str]:
        """Return the operations whose result went to the backend."""
        return [
            data["data"]["operation_id"]
            for event, data in self.sent
            if event == "operation:result"
        ]

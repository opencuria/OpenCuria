"""Workers and providers shared by the durable command tests."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from apps.harness.execution.worker import (
    ExecutionWorker,
    SupervisedJobs,
    WorkerSettings,
)
from apps.harness.tests.fakes import FakeProvider


class HeldProvider(FakeProvider):
    def __init__(self):
        super().__init__([])
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def chat_stream(self, *args, **kwargs):
        self.entered.set()
        await self.release.wait()
        async for delta in super().chat_stream(*args, **kwargs):
            yield delta


def worker_for(service, execution_guards):
    if isinstance(service, SimpleNamespace):
        service.shutdown_runs = AsyncMock()
        service.request_stop = AsyncMock()

    async def scheduler_start(*, before_dispatch):
        await before_dispatch()

    return ExecutionWorker(
        service,
        SupervisedJobs(
            scheduler=SimpleNamespace(
                start=AsyncMock(side_effect=scheduler_start), stop=AsyncMock()
            ),
            notifications=SimpleNamespace(start=AsyncMock(), stop=AsyncMock()),
            recovery=SimpleNamespace(start=AsyncMock(), stop=AsyncMock()),
        ),
        guard=execution_guards(),
        settings=WorkerSettings(
            start_transport=AsyncMock(), stop_transport=AsyncMock(), interval=0.001
        ),
    )

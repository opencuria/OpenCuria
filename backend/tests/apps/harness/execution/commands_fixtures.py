"""Workers, service doubles and command readers shared by the durable command tests."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Collection
from datetime import timedelta
from unittest.mock import AsyncMock, NonCallableMock

from django.utils import timezone

from apps.harness.execution.worker import (
    BackgroundWorker,
    ExecutionScheduler,
    ExecutionWorker,
    SupervisedJobs,
    WorkerSettings,
)
from apps.harness.models.commands import (
    EXECUTION_HEARTBEAT_TTL_SECONDS,
    HarnessCommand,
    HarnessExecutionHeartbeat,
)
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.services import HarnessService
from common.process_ownership import ExecutionProcessGuard
from tests.apps.harness.support.fakes import FakeProvider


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


def service_double(**attributes: object) -> HarnessService:
    """A harness service exposing only *attributes* plus the worker's stop hooks.

    Like a namespace, every other attribute is missing (AttributeError).
    """
    attributes.setdefault("shutdown_runs", AsyncMock())
    attributes.setdefault("request_stop", AsyncMock())
    double = NonCallableMock(spec_set=list(attributes))
    double.configure_mock(**attributes)
    return double


def job_double() -> AsyncMock:
    """A supervised background job recording its start and stop awaits."""
    return AsyncMock(spec_set=BackgroundWorker)


def scheduler_double() -> AsyncMock:
    """A scheduler that runs the recovery hook before it would dispatch."""

    async def start(*, before_dispatch: Callable[[], Awaitable[None]]) -> None:
        await before_dispatch()

    scheduler = AsyncMock(spec_set=ExecutionScheduler)
    scheduler.start.side_effect = start
    return scheduler


def worker_for(
    service: HarnessService,
    execution_guards: Callable[[], ExecutionProcessGuard],
    *,
    jobs: SupervisedJobs | None = None,
    settings: WorkerSettings | None = None,
) -> ExecutionWorker:
    """An execution worker with idle background jobs and no runner transport."""
    return ExecutionWorker(
        service,
        jobs
        or SupervisedJobs(
            scheduler=scheduler_double(),
            notifications=job_double(),
            recovery=job_double(),
        ),
        guard=execution_guards(),
        settings=settings
        or WorkerSettings(
            start_transport=AsyncMock(), stop_transport=AsyncMock(), interval=0.001
        ),
    )


def claim(
    owner_id: uuid.UUID, *, allowed_kinds: Collection[str] | None = None
) -> HarnessCommand:
    """Claim the next command, which the test expects to exist."""
    row = Commands.claim(owner_id, allowed_kinds=allowed_kinds)
    assert row is not None
    return row


def failure_code(command: HarnessCommand) -> str:
    """Return the error code of a command that completed with a failure."""
    result = Commands.decode_result(command)
    assert result["ok"] is False
    return result["error"]["code"]


def expire_presence(owner_id: uuid.UUID) -> None:
    """Age an owner's heartbeat past the presence TTL."""
    HarnessExecutionHeartbeat.objects.filter(owner_id=owner_id).update(
        beat_at=timezone.now() - timedelta(seconds=EXECUTION_HEARTBEAT_TTL_SECONDS + 1)
    )

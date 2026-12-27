"""Workers, service doubles and command readers shared by the durable command tests."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Collection
from contextlib import nullcontext
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, NonCallableMock

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.contracts.workers import WorkerIdentity
from apps.harness.execution.command_lane import CommandLane
from apps.harness.execution.handover import RunHandover
from apps.harness.execution.membership import MembershipTiming, WorkerMembership
from apps.harness.execution.worker import (
    BackgroundWorker,
    DrainableWorker,
    ExecutionWorker,
    LaunchingWorker,
    SupervisedJobs,
    WorkerSettings,
)
from apps.harness.models.commands import (
    EXECUTION_HEARTBEAT_TTL_SECONDS,
    HarnessCommand,
    HarnessExecutionHeartbeat,
)
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.sessions import HarnessMessageRole, HarnessSession
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.services import HarnessService
from tests.apps.harness.support.fakes import FakeProvider

#: How often the loops of a test worker look.
FAST = 0.005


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


def local_runs_double(*, busy: bool = False) -> Mock:
    """The runs of a process, none by default."""
    return Mock(busy=busy, owned=dict, fence_of=Mock(return_value=None))


def service_double(**attributes: object) -> HarnessService:
    """A harness service exposing only *attributes* plus what the worker reads.

    Like a namespace, every other attribute is missing (AttributeError).
    """
    attributes.setdefault("shutdown_runs", AsyncMock())
    attributes.setdefault("request_stop", AsyncMock())
    attributes.setdefault("run_service_for_engine", Mock())
    attributes.setdefault("background", Mock(busy=False))
    attributes.setdefault("skills", Mock())
    attributes.setdefault("local_runs", local_runs_double())
    # No run is on its way anywhere.
    attributes.setdefault("handovers", Mock(attending=lambda _id: nullcontext()))
    double = NonCallableMock(spec_set=list(attributes))
    double.configure_mock(**attributes)
    return double


def job_double() -> AsyncMock:
    """A supervised background job recording its start and stop awaits."""
    return AsyncMock(spec_set=BackgroundWorker)


def drainable_double() -> AsyncMock:
    """A job that may drain; it is never busy."""
    return AsyncMock(spec_set=DrainableWorker, busy=False)


def launching_double() -> AsyncMock:
    """A scheduler without launches."""
    return AsyncMock(spec_set=LaunchingWorker, busy=False)


def idle_jobs() -> SupervisedJobs:
    """Background jobs that do nothing."""
    return SupervisedJobs(
        scheduler=launching_double(),
        notifications=job_double(),
        plugin_setups=drainable_double(),
    )


def worker_for(
    service: HarnessService,
    *,
    jobs: SupervisedJobs | None = None,
    settings: WorkerSettings | None = None,
    handover: RunHandover | None = None,
    release: str = "",
    timing: MembershipTiming | None = None,
) -> ExecutionWorker:
    """An execution worker with idle background jobs and no runner transport."""
    return ExecutionWorker(
        service,
        WorkerMembership(
            WorkerIdentity(uuid.uuid4(), release=release),
            service.local_runs,
            timing=timing or MembershipTiming(beat=FAST, standby_beat=FAST),
        ),
        jobs or idle_jobs(),
        settings=settings or fast_settings(),
        handover=handover or Mock(spec_set=RunHandover),
    )


def fast_settings(**changes: Any) -> WorkerSettings:
    """Settings of a test worker: no runner transport, short intervals."""
    chosen: dict[str, Any] = {
        "interval": FAST,
        "stop_handover_seconds": 0.05,
        "start_transport": AsyncMock(),
        "stop_transport": AsyncMock(),
        **changes,
    }
    return WorkerSettings(**chosen)


def present(
    owner_id: uuid.UUID | None = None, *, age: float = 0, **fields: object
) -> uuid.UUID:
    """Add a worker (the active one unless *fields* say otherwise)."""
    now = timezone.now()
    owner_id = owner_id or uuid.uuid4()
    HarnessExecutionHeartbeat.objects.create(
        **{
            "owner_id": owner_id,
            "beat_at": now - timedelta(seconds=age),
            "started_at": now - timedelta(seconds=age),
            "state": "active",
            **fields,
        }
    )
    return owner_id


def running(
    session: HarnessSession, worker_id: uuid.UUID | None, **fields: object
) -> HarnessRun:
    """Let the session be in a run that *worker_id* drives."""
    HarnessSession.objects.filter(id=session.id).update(status="busy")
    assistant = HarnessMessageRepository.create(
        session_id=session.id, role=HarnessMessageRole.ASSISTANT
    )
    return HarnessRun.objects.create(
        **{
            "session": session,
            "assistant_message": assistant,
            "organization_id": session.organization_id,
            "harness_id": session.harness_id,
            "worker_id": worker_id,
            "status": "running",
            **fields,
        }
    )


def move(run: HarnessRun, worker_id: uuid.UUID) -> None:
    """Take a run over as another worker does: with a token of its own."""
    HarnessRun.objects.filter(id=run.id).update(
        worker_id=worker_id, owner_token=uuid.uuid4()
    )


async def lane_for(
    service: HarnessService, *, interval: float = 0.001, **limits: int
) -> CommandLane:
    """The command lane of an active worker; nothing is claimed before ``start``."""
    owner_id = await sync_to_async(present)()
    return CommandLane(service, owner_id, interval=interval, **limits)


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

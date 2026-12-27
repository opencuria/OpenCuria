"""What the installer asks of the execution workers (``manage.py execution_*``)."""

from __future__ import annotations

from datetime import datetime

from django.utils import timezone
from typing_extensions import TypedDict

from apps.harness.models.commands import (
    EXECUTION_DEAD_AFTER_SECONDS,
    ExecutionWorkerState,
    HarnessExecutionHeartbeat,
)
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.repositories.execution_workers import ExecutionWorkerRepository


class WorkerStatus(TypedDict):
    """One execution worker as ``manage.py execution_status`` prints it."""

    owner_id: str
    release: str
    version: str
    #: ``active``, ``draining`` or ``standby``.
    state: str
    #: Whether it beat recently; a crashed worker keeps its row for a while.
    alive: bool
    #: Whether it admits nothing because of ``execution_pause``.
    paused: bool
    #: The runs it executes. One that was handed over belongs to nobody.
    runs: int
    started_at: str | None
    draining_since: str | None
    beat_at: str


class ExecutionStatus(TypedDict):
    """Every execution worker and the runs that wait for one."""

    workers: list[WorkerStatus]
    unowned_runs: int


def _time(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def _worker_status(
    row: HarnessExecutionHeartbeat, *, runs: int, now: datetime
) -> WorkerStatus:
    return {
        "owner_id": str(row.owner_id),
        "release": row.release,
        "version": row.version,
        "state": row.state,
        "alive": (now - row.beat_at).total_seconds() < EXECUTION_DEAD_AFTER_SECONDS,
        "paused": row.paused_until is not None and row.paused_until > now,
        "runs": runs,
        "started_at": _time(row.started_at),
        "draining_since": _time(row.draining_since),
        "beat_at": row.beat_at.isoformat(),
    }


def execution_status() -> ExecutionStatus:
    """Read the workers, the oldest first, and how many runs each executes."""
    runs = HarnessRunRepository.count_by_worker()
    now = timezone.now()
    workers = [
        _worker_status(row, runs=runs.pop(row.owner_id, 0), now=now)
        for row in ExecutionWorkerRepository.list_all()
    ]
    unowned_runs = sum(runs.values())
    return {"workers": workers, "unowned_runs": unowned_runs}


def finishing_runs() -> int:
    """Count the runs that replaced workers which still live bring to their end."""
    return sum(
        worker["runs"]
        for worker in execution_status()["workers"]
        if worker["alive"] and worker["state"] == ExecutionWorkerState.DRAINING.value
    )


def activate_worker(target: str) -> HarnessExecutionHeartbeat:
    """Give the work to the worker *target* (owner, release or version).

    Raises:
        NoSuchWorkerError: When no live worker matches.
    """
    return ExecutionWorkerRepository.activate(target)


def pause_execution(seconds: float) -> None:
    """Admit no runs until :func:`resume_execution`, at most for *seconds*."""
    ExecutionWorkerRepository.pause(seconds)


def resume_execution() -> None:
    """Admit runs again; without a pause do nothing."""
    ExecutionWorkerRepository.resume()

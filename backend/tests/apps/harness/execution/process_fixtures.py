"""Execution workers in processes of their own, sharing only the database."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import uuid
from asyncio.subprocess import Process
from collections.abc import Callable
from pathlib import Path

from asgiref.sync import sync_to_async
from django.db import connection

from apps.harness.contracts.runs import StartRunOptions
from apps.harness.execution.commands import HarnessCommandClient, RemoteHarnessService
from apps.harness.models.commands import HarnessExecutionHeartbeat
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.services import HarnessService
from tests.apps.harness.support.helpers import poll_until

BACKEND_ROOT = Path(__file__).resolve().parents[4]
#: Starting an interpreter with the whole backend takes seconds.
PATIENCE = 40.0
#: An unpacked earlier release (``scripts/release/mixed_versions.py``). The worker
#: ``r1`` of every test with several workers is of that release then.
OLDER_RELEASE = (
    Path(os.environ["OLDER_RELEASE"]) if "OLDER_RELEASE" in os.environ else None
)
#: What a run looks like to its user.
Outcome = tuple[str, str, str]


def _program(release: str) -> tuple[str, Path]:
    """Return the interpreter and the backend that a worker of *release* runs."""
    if OLDER_RELEASE is None or release != "r1":
        return sys.executable, BACKEND_ROOT
    backend = OLDER_RELEASE / "backend"
    return str(backend / ".venv" / "bin" / "python"), backend


def process_environment(state: Path) -> dict[str, str]:
    """Let a process use this test's database, and no Redis: rows are polled."""
    database = connection.settings_dict
    return {
        **os.environ,  # With the settings module of this test run.
        **{
            f"DB_{key}": str(database[key])
            for key in ("HOST", "PORT", "USER", "PASSWORD", "NAME")
        },
        "REDIS_URL": "redis://127.0.0.1:1/0",
        "TEST_STATE_DIR": str(state),
    }


class WorkerProcess:
    """One started execution worker."""

    def __init__(self, release: str, process: Process, log: Path) -> None:
        self.release = release
        self.process = process
        self.log = log

    async def row(self) -> HarnessExecutionHeartbeat | None:
        """Return what the database knows about it."""
        return await HarnessExecutionHeartbeat.objects.filter(
            release=self.release
        ).afirst()

    async def reach(self, state: str) -> uuid.UUID:
        """Wait until it is in *state*; return its owner id."""
        found: list[uuid.UUID] = []

        async def reached() -> bool:
            if self.process.returncode is not None:
                raise AssertionError(f"{self.release} ended early:\n{self.tail()}")
            row = await self.row()
            if row is not None and row.state == state:
                found.append(row.owner_id)
            return bool(found)

        await self._patiently(reached, f"never became {state}")
        return found[0]

    async def end(self) -> int:
        """Wait until the process ended; return its exit code."""
        await self._patiently(
            lambda: self.process.returncode is not None, "did not end"
        )
        return await self.process.wait()

    async def _patiently(self, condition: Callable[[], object], failure: str) -> None:
        try:
            await poll_until(condition, within=PATIENCE, interval=0.05)
        except TimeoutError:
            raise AssertionError(f"{self.release} {failure}:\n{self.tail()}") from None

    def tail(self) -> str:
        """Return the end of its log."""
        return self.log.read_text()[-4000:]


class Installation:
    """The workers of one test and the API that sends them requests."""

    def __init__(self, state: Path, client: HarnessCommandClient) -> None:
        self.state = state
        self.api = RemoteHarnessService(HarnessService(), client=client)
        self.workers: list[WorkerProcess] = []

    async def spawn(self, release: str) -> WorkerProcess:
        """Start a worker without waiting for it."""
        interpreter, backend = _program(release)
        log = self.state / f"{len(self.workers)}-{release}.log"
        with log.open("wb") as output:
            process = await asyncio.create_subprocess_exec(
                interpreter,
                "-m",
                "tests.apps.harness.support.worker_process",
                env={
                    **process_environment(self.state),
                    "OPENCURIA_RELEASE": release,
                },
                cwd=backend,
                stdout=output,
                stderr=output,
            )
        worker = WorkerProcess(release, process, log)
        self.workers.append(worker)
        return worker

    async def start(self, release: str, *, state: str = "active") -> WorkerProcess:
        """Start a worker and wait until it is in *state*."""
        worker = await self.spawn(release)
        await worker.reach(state)
        return worker

    async def begin(
        self, session: HarnessSession, run: str, *, question: str = ""
    ) -> HarnessMessage:
        """Start *run* in the session; return once its model answers.

        With a *question* the model asks the user first.
        """
        message = await self.api.start_run(
            session,
            f"{run}\n{question}".strip(),
            StartRunOptions(organization_id=session.organization_id),
        )
        await poll_until(
            (self.state / f"entered-{run}").exists, within=PATIENCE, interval=0.02
        )
        return message

    async def asked(self, session: HarnessSession) -> QuestionRequest:
        """Return the question the session waits for."""
        rows = QuestionRequest.objects.filter(session_id=session.id, status="pending")
        await poll_until(rows.aexists, within=PATIENCE, interval=0.05)
        return await rows.aget()

    async def reply(self, question: QuestionRequest, answer: str) -> None:
        """Answer the question like the API does."""
        await self.api.interactions.resolve_question(
            session=await HarnessSession.objects.aget(id=question.session_id),
            question_id=question.id,
            answers=[[answer]],
        )

    def finish(self, run: str) -> None:
        """Let the model end the answer of *run*."""
        (self.state / f"release-{run}").touch()

    async def settled(self, message: HarnessMessage) -> Outcome:
        """Wait until the run ended; return its finish, error and session status."""

        async def ended() -> bool:
            return not await HarnessRun.objects.filter(
                assistant_message=message,
                status__in=("starting", "running", "closing"),
            ).aexists()

        await poll_until(ended, within=PATIENCE, interval=0.05)
        row = await HarnessMessage.objects.select_related("session").aget(id=message.id)
        assert row.completed_at is not None
        return row.finish, row.error, row.session.status

    async def close(self) -> None:
        """End every process that is still there."""
        for worker in self.workers:
            if worker.process.returncode is None:
                worker.process.send_signal(signal.SIGCONT)
                worker.process.kill()
        for worker in self.workers:
            await worker.process.wait()


async def owner_of(message: HarnessMessage) -> uuid.UUID | None:
    """Return the worker that drives the run of *message*."""
    run = await HarnessRun.objects.aget(assistant_message=message)
    return run.worker_id


def _written(session_id: uuid.UUID) -> list[dict[str, object]]:
    return [
        row
        for rows in (
            HarnessSession.objects.filter(id=session_id),
            HarnessMessage.objects.filter(session_id=session_id).order_by("id"),
            HarnessPart.objects.filter(message__session_id=session_id).order_by("id"),
            HarnessRun.objects.filter(session_id=session_id).order_by("id"),
        )
        for row in rows.values()
    ]


async def everything_written(session: HarnessSession) -> list[dict[str, object]]:
    """Return every row of the session that a run writes."""
    return await sync_to_async(_written)(session.id)

"""Run agents and supervised jobs independently from HTTP/Socket.IO workers."""

from __future__ import annotations

import asyncio
import signal
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand
from typing_extensions import override

from apps.harness.contracts.workers import WorkerIdentity
from common.bounded_run import run_bounded
from common.wake_signals import wake_signals
from config.execution import create_execution_worker, name_database_clients


class Command(BaseCommand):
    """Own the runs of one execution worker until it is stopped or replaced."""

    help = "Run an execution worker; ends by itself once a newer one replaced it"

    @override
    def handle(self, *args: object, **options: object) -> None:
        """Keep API lifetimes separate from agent and background-job ownership."""
        worker = WorkerIdentity(
            uuid.uuid4(),
            release=settings.OPENCURIA_RELEASE,
            version=settings.OPENCURIA_VERSION,
        )
        name_database_clients(worker)
        run_bounded(self._run(worker))

    async def _run(self, identity: WorkerIdentity) -> None:
        worker = create_execution_worker(identity)
        stopped = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(signum, stopped.set)
        try:
            await worker.start()
            drained = asyncio.create_task(worker.wait_drained())
            drained.add_done_callback(lambda _: stopped.set())
            await stopped.wait()
        finally:
            await worker.stop()
            await wake_signals().close()

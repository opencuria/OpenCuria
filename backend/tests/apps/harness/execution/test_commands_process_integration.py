"""Real independent processes sharing only durable command/conversation storage."""

from __future__ import annotations

import asyncio
import os
import sys
import textwrap
from pathlib import Path

import pytest
from asgiref.sync import sync_to_async
from django.db import connection

from apps.harness.execution.commands import RemoteHarnessService
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from tests.apps.harness.support.helpers import create_session, poll_until

BACKEND_ROOT = Path(__file__).resolve().parents[4]


@pytest.mark.django_db(transaction=True)
async def test_native_execution_survives_request_process_exit(
    harness_workspace, tmp_path
):
    """A request exits, the provider continues in another process, then settles."""
    session = await sync_to_async(create_session)(harness_workspace)
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings.development",
        # The processes work on this test's database.
        "DB_NAME": str(connection.settings_dict["NAME"]),
        # Without Redis the processes find each other's rows by polling.
        "REDIS_URL": "redis://127.0.0.1:1/0",
        "TEST_SESSION_ID": str(session.id),
        "TEST_STATE_DIR": str(tmp_path),
    }
    worker_code = textwrap.dedent("""
        import asyncio, os, uuid
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        import django
        django.setup()
        from apps.harness.services import HarnessService
        from apps.harness.execution.worker import ExecutionWorker, SupervisedJobs, WorkerSettings
        from tests.apps.harness.support.fakes import FakeProvider
        from common.process_ownership import ExecutionProcessGuard
        state = Path(os.environ["TEST_STATE_DIR"])
        class Provider(FakeProvider):
            async def chat_stream(self, *args, **kwargs):
                (state / "provider-entered").touch()
                while not (state / "release").exists():
                    await asyncio.sleep(0.01)
                async for delta in super().chat_stream(*args, **kwargs):
                    yield delta
        async def main():
            service = HarnessService(provider_factory=lambda _: Provider([]), emit=AsyncMock())
            async def scheduler_start(*, before_dispatch):
                await before_dispatch()
            worker = ExecutionWorker(service,
                SupervisedJobs(
                    scheduler=SimpleNamespace(start=AsyncMock(side_effect=scheduler_start), stop=AsyncMock()),
                    recovery=SimpleNamespace(start=AsyncMock(), stop=AsyncMock()),
                    notifications=SimpleNamespace(start=AsyncMock(), stop=AsyncMock())),
                guard=ExecutionProcessGuard(state / "worker.lock"),
                settings=WorkerSettings(start_transport=AsyncMock(), stop_transport=AsyncMock(), interval=0.005))
            await worker.start()
            (state / "ready").touch()
            try:
                while not (state / "stop").exists():
                    await asyncio.sleep(0.01)
            finally:
                await worker.stop()
        asyncio.run(main())
    """)
    # The request process submits through the durable command facade only.
    api_code = textwrap.dedent(f"""
        import asyncio, os, uuid
        from pathlib import Path
        import django
        django.setup()
        from apps.harness.contracts.runs import StartRunOptions
        from apps.harness.services import HarnessService
        from {RemoteHarnessService.__module__} import RemoteHarnessService
        from apps.harness.repositories.sessions import HarnessSessionRepository
        session = HarnessSessionRepository.get_by_id(uuid.UUID(os.environ["TEST_SESSION_ID"]))
        async def main():
            service = RemoteHarnessService(HarnessService())
            options = StartRunOptions(organization_id=session.organization_id)
            message = await service.start_run(session, "continue after my API exits", options)
            (Path(os.environ["TEST_STATE_DIR"]) / "assistant-id").write_text(str(message.id))
        asyncio.run(main())
    """)

    async def wait_for(predicate):
        await poll_until(lambda: asyncio.to_thread(predicate), within=10, interval=0.01)

    @sync_to_async
    def persisted() -> str:
        return HarnessSession.objects.values_list("status", flat=True).get(
            id=session.id
        )

    async def is_idle() -> bool:
        return await persisted() == "idle"

    log = (tmp_path / "worker.log").open("wb")
    worker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        worker_code,
        env=env,
        cwd=BACKEND_ROOT,
        stdout=log,
        stderr=log,
    )
    try:
        await wait_for((tmp_path / "ready").exists)
        request = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            api_code,
            env=env,
            cwd=BACKEND_ROOT,
            stdout=log,
            stderr=log,
        )
        assert await asyncio.wait_for(request.wait(), 10) == 0, (
            tmp_path / "worker.log"
        ).read_text()
        await wait_for((tmp_path / "provider-entered").exists)
        assert worker.returncode is None
        assert await persisted() == "busy"
        # No request process remains. The independent owner completes the turn.
        (tmp_path / "release").touch()
        await poll_until(is_idle, within=10, interval=0.01)
        assistant = await HarnessMessage.objects.aget(
            id=(tmp_path / "assistant-id").read_text()
        )
        assert assistant.finish == "stop"
        assert assistant.completed_at is not None
    finally:
        (tmp_path / "release").touch()
        (tmp_path / "stop").touch()
        try:
            await asyncio.wait_for(worker.wait(), 10)
        except TimeoutError:
            worker.kill()
            await worker.wait()
        log.close()

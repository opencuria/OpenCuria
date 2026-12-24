"""API restarts own transport only; execution and jobs have another lifetime."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.typing import ASGIReceiveEvent, ASGISendEvent, LifespanScope

from config import asgi
from tests.config.interpreter_fixtures import run_python


def test_requests_neither_load_the_routes_nor_wait_for_startup_objects():
    """Routes are loaded up front and left out of every garbage collection."""
    result = run_python(
        "import gc, sys; import config.asgi; "
        "print('config.urls' in sys.modules, "
        "gc.get_freeze_count() > 10 * len(gc.get_objects()))",
        DJANGO_SETTINGS_MODULE="config.settings.development",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "True True"


@pytest.mark.parametrize("startup_fails", [False, True])
async def test_asgi_lifespan_owns_only_reply_transport(monkeypatch, startup_fails):
    from apps.runners.services import reply_routing as runner_reply_relay

    start = AsyncMock(
        side_effect=RuntimeError("transport unavailable") if startup_fails else None
    )
    stop = AsyncMock()
    monkeypatch.setattr(runner_reply_relay, "start_runner_reply_relay", start)
    monkeypatch.setattr(runner_reply_relay, "stop_runner_reply_relay", stop)
    scheduler = Mock(side_effect=AssertionError("API must not construct a scheduler"))
    recovery = Mock(
        side_effect=AssertionError("API must not recover native executions")
    )
    notifications = Mock(side_effect=AssertionError("API must not own background jobs"))
    monkeypatch.setattr(
        "apps.scheduled_tasks.services.scheduler.ScheduledTaskScheduler", scheduler
    )
    monkeypatch.setattr(
        "apps.harness.execution.recovery_worker.HarnessRecoveryWorker", recovery
    )
    monkeypatch.setattr(
        "apps.notifications.services.worker.NotificationWorker", notifications
    )
    incoming: asyncio.Queue[ASGIReceiveEvent] = asyncio.Queue()
    outgoing: list[ASGISendEvent] = []
    await incoming.put({"type": "lifespan.startup"})
    await incoming.put({"type": "lifespan.shutdown"})

    async def send(message: ASGISendEvent) -> None:
        outgoing.append(message)

    scope: LifespanScope = {
        "type": "lifespan",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
    }
    await asgi.application(scope, incoming.get, send)
    start.assert_awaited_once()
    stop.assert_awaited_once()
    scheduler.assert_not_called()
    recovery.assert_not_called()
    notifications.assert_not_called()
    assert [message["type"] for message in outgoing] == (
        ["lifespan.startup.failed"]
        if startup_fails
        else ["lifespan.startup.complete", "lifespan.shutdown.complete"]
    )

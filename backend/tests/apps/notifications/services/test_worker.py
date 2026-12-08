"""Tests for the notification delivery loop of the execution worker."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from django.utils import timezone
from structlog.testing import capture_logs
from typing_extensions import override

from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage
from apps.notifications.models import PushDelivery
from apps.notifications.services import worker as worker_module
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.outbox import NotificationOutbox
from apps.notifications.services.worker import NotificationWorker

#: The real sleep, kept before a test replaces the loop's pauses.
_real_sleep = asyncio.sleep


class _Delivery(NotificationDelivery):
    """Delivers a scripted sequence; raises entries that are exceptions."""

    def __init__(self, script: list[Any]) -> None:
        super().__init__(Mock(close=AsyncMock()), activity=Mock())
        self.script = script
        self.calls = 0

    @override
    async def process_one(self) -> bool:
        self.calls += 1
        step = self.script.pop(0) if self.script else False
        if isinstance(step, BaseException):
            raise step
        return bool(step)


@pytest.fixture
def fast_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the loop's pauses without waiting for them."""
    pauses: list[float] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)
        await _real_sleep(0)

    monkeypatch.setattr(worker_module.asyncio, "sleep", sleep)
    return pauses


async def _run_until(condition: Any, worker: NotificationWorker) -> None:
    await worker.start()
    for _ in range(200):
        if condition():
            break
        await _real_sleep(0)
    await worker.stop()


async def test_the_loop_repairs_beats_and_delivers(fast_sleep: list[float]) -> None:
    """Repair and heartbeat run first; busy delivery continues without a pause."""
    outbox = Mock(repair=AsyncMock(), record_heartbeat=AsyncMock())
    delivery = _Delivery([True, True, False])
    worker = NotificationWorker(outbox=outbox, delivery=delivery)

    await _run_until(lambda: delivery.calls >= 3, worker)

    outbox.repair.assert_awaited_once()
    outbox.record_heartbeat.assert_awaited_once()
    assert fast_sleep[:3] == [0, 0, 1]
    close = delivery.proxy.close
    assert isinstance(close, AsyncMock)
    close.assert_awaited_once()


async def test_a_failing_iteration_is_logged_without_its_text(
    fast_sleep: list[float],
) -> None:
    """Errors may carry plaintext: only the type is logged; the loop goes on."""
    outbox = Mock(repair=AsyncMock(), record_heartbeat=AsyncMock())
    delivery = _Delivery([ValueError("push for alice: hello secret"), True])
    worker = NotificationWorker(outbox=outbox, delivery=delivery)

    with capture_logs() as logs:
        await _run_until(lambda: delivery.calls >= 2, worker)

    [failure] = [
        log
        for log in logs
        if log["event"] == "mobile_notification_worker_iteration_failed"
    ]
    assert failure["error_type"] == "ValueError"
    assert "secret" not in repr(failure)
    assert 5 in fast_sleep


async def test_start_is_idempotent_and_stop_is_safe_before_start() -> None:
    """A second start reuses the task; stop without start does nothing."""
    idle = NotificationWorker(outbox=Mock(), delivery=None)
    await idle.stop()

    outbox = Mock(repair=AsyncMock(), record_heartbeat=AsyncMock())
    delivery = _Delivery([])
    worker = NotificationWorker(outbox=outbox, delivery=delivery)
    await worker.start()
    task = worker._task
    await worker.start()

    assert worker._task is task
    await worker.stop()
    assert worker._task is None


@pytest.mark.django_db(transaction=True)
def test_worker_repairs_missed_harness_events_through_activity_service(setup, device):
    org, _, workspace, session, message = setup
    HarnessMessage.objects.filter(id=message.id).update(completed_at=timezone.now())
    question = QuestionRequest.objects.create(
        organization_id=org.id, workspace_id=workspace.id, session_id=session.id
    )
    delivery = AsyncMock()
    delivery.process_one.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(NotificationWorker._run(NotificationOutbox(), delivery))
    assert set(
        PushDelivery.objects.filter(device=device, kind="alert").values_list(
            "event_key", flat=True
        )
    ) == {f"finished:{message.id}", f"gate:{question.id}:waiting_for_input"}

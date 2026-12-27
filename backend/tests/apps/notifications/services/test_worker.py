"""Tests for the notification delivery loop of the execution worker."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from django.utils import timezone

from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage
from apps.notifications.models import PushDelivery
from apps.notifications.services import worker as worker_module
from apps.notifications.services.outbox import NotificationOutbox
from apps.notifications.services.worker import NotificationWorker
from tests.support.rendered_logs import SECRET, rendered_logs

#: The real sleep, kept before a test replaces the loop's pauses.
_real_sleep = asyncio.sleep


class _Delivery:
    """Has the scripted attempts due; raises entries that are exceptions."""

    def __init__(self, script: list[Any]) -> None:
        self.script = script
        self.calls = 0

    async def next_attempt(self) -> Coroutine[None, None, None] | None:
        self.calls += 1
        step = self.script.pop(0) if self.script else None
        if isinstance(step, BaseException):
            raise step
        return step() if step else None


async def _attempt() -> None:
    """An attempt that ends at once."""


def _proxy() -> Mock:
    return Mock(close=AsyncMock())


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


@pytest.mark.parametrize("uptime", [5.0, 100_000.0])
async def test_the_loop_repairs_and_delivers(
    fast_sleep: list[float], monkeypatch: pytest.MonkeyPatch, uptime: float
) -> None:
    """Repair runs first, also right after the host booted.

    time.monotonic() counts from the boot; busy delivery continues without a
    pause.
    """
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: uptime)
    )
    outbox = Mock(repair=AsyncMock())
    delivery = _Delivery([_attempt, _attempt])
    proxy = _proxy()
    worker = NotificationWorker(outbox=outbox, proxy=proxy, deliveries=[delivery])

    await _run_until(lambda: len(fast_sleep) >= 3, worker)

    outbox.repair.assert_awaited_once()
    assert fast_sleep[:3] == [0, 0, 1]
    proxy.close.assert_awaited_once()


async def test_a_failing_iteration_is_logged_without_its_text(
    fast_sleep: list[float],
) -> None:
    """Errors may carry plaintext: types and frames only; the loop goes on."""
    outbox = Mock(repair=AsyncMock())
    delivery = _Delivery([ValueError(f"push for alice: {SECRET}"), _attempt])
    worker = NotificationWorker(outbox=outbox, proxy=_proxy(), deliveries=[delivery])

    with rendered_logs() as logs:
        await _run_until(lambda: delivery.calls >= 2, worker)

    logs.assert_secret_safe(
        "mobile_notification_worker_iteration_failed", error="ValueError"
    )
    assert "alice" not in logs.text
    assert 5 in fast_sleep


async def test_a_hanging_request_holds_up_no_other_device(
    fast_sleep: list[float],
) -> None:
    """Alerts and activities of other phones go on; the number is bounded."""
    released, finished = asyncio.Event(), 0

    async def hang() -> None:
        await released.wait()

    async def deliver() -> None:
        nonlocal finished
        finished += 1

    slow = _Delivery([hang] * 20)
    quick = _Delivery([deliver] * 3)
    worker = NotificationWorker(
        outbox=Mock(repair=AsyncMock()), proxy=_proxy(), deliveries=[slow, quick]
    )
    await _run_until(lambda: finished == 3, worker)
    assert finished == 3

    crowded = _Delivery([hang] * 20)
    worker = NotificationWorker(
        outbox=Mock(repair=AsyncMock()), proxy=_proxy(), deliveries=[crowded]
    )
    await _run_until(lambda: False, worker)
    assert crowded.calls == worker_module.MAX_CONCURRENT


async def test_an_attempt_that_cannot_settle_is_logged_without_its_text(
    fast_sleep: list[float],
) -> None:
    failure = RuntimeError(f"push for alice: {SECRET}")

    async def fail() -> None:
        raise failure

    delivery = _Delivery([fail])
    worker = NotificationWorker(
        outbox=Mock(repair=AsyncMock()), proxy=_proxy(), deliveries=[delivery]
    )
    with rendered_logs() as logs:
        await _run_until(lambda: delivery.calls >= 3, worker)

    logs.assert_secret_safe("mobile_notification_attempt_failed")
    assert "alice" not in logs.text


async def test_start_is_idempotent_and_stop_is_safe_before_start() -> None:
    """A second start reuses the task; stop without start does nothing."""
    idle = NotificationWorker(outbox=Mock())
    await idle.stop()

    outbox = Mock(repair=AsyncMock())
    delivery = _Delivery([])
    worker = NotificationWorker(outbox=outbox, proxy=_proxy(), deliveries=[delivery])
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
    delivery = _Delivery([asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(NotificationWorker._run(NotificationOutbox(), [delivery]))
    assert set(
        PushDelivery.objects.filter(device=device).values_list("event_key", flat=True)
    ) == {f"finished:{message.id}", f"gate:{question.id}:waiting_for_input"}


async def test_a_worker_that_starts_again_opens_a_new_connection(
    fast_sleep: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An execution worker that gets its work back delivers again."""
    proxies: list[Mock] = []

    def connect() -> Mock:
        proxies.append(_proxy())
        return proxies[-1]

    monkeypatch.setattr(worker_module, "PushProxyClient", connect)
    monkeypatch.setattr(
        worker_module, "NotificationOutbox", lambda: Mock(repair=Mock())
    )
    worker = NotificationWorker(deliveries=(_Delivery([]),))
    for _ in range(2):
        await worker.start()
        await worker.stop()
    assert len(proxies) == 2
    for proxy in proxies:
        proxy.close.assert_awaited_once()

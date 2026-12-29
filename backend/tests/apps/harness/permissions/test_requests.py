"""Tests for requests whose first answer counts and is used once."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.harness.models.interactions import QuestionRequest
from apps.harness.permissions import requests
from apps.harness.permissions.models import PermissionRequest
from apps.harness.permissions.requests import (
    answered_signal,
    consume_request,
    settle_request,
)
from common.write_fence import write_fence

pytestmark = pytest.mark.django_db


class TakenOver:
    """The fence of a worker whose run continues elsewhere."""

    def hold(self) -> None:
        """Refuse every write."""
        raise PermissionError("not ours")


@pytest.fixture(params=[PermissionRequest, QuestionRequest])
def request_row(request: pytest.FixtureRequest) -> Any:
    """A pending request of either kind."""
    return request.param.objects.create(
        organization_id=uuid.uuid4(), session_id=uuid.uuid4()
    )


@pytest.fixture
def signals(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The wake signals that were sent."""
    sent: list[str] = []

    class Signals:
        def notify(self, name: str) -> None:
            sent.append(name)

    monkeypatch.setattr(requests, "wake_signals", Signals)
    return sent


def test_the_first_answer_counts_and_wakes_whoever_waits(
    request_row, signals, django_capture_on_commit_callbacks
):
    rows = type(request_row).objects.all()
    with django_capture_on_commit_callbacks(execute=True):
        assert settle_request(rows, request_row.id, status="approved")
        assert signals == []  # Nobody is woken before the answer is there.
        assert not settle_request(rows, request_row.id, status="rejected")
        assert not settle_request(rows, uuid.uuid4(), status="approved")
    assert signals == [answered_signal(request_row.id)]
    request_row.refresh_from_db()
    assert request_row.status == "approved"
    assert request_row.resolved_at is not None


def test_an_answer_is_used_once_and_only_when_there_is_one(request_row, signals):
    rows = type(request_row).objects.all()
    first, later = timezone.now(), timezone.now() + timedelta(seconds=1)
    assert not consume_request(rows, request_row.id, first)
    settle_request(rows, request_row.id, status="approved")
    assert consume_request(rows, request_row.id, first)
    assert not consume_request(rows, request_row.id, later)
    # Whoever used it and lost the answer to an outage may ask again.
    assert consume_request(rows, request_row.id, first)
    request_row.refresh_from_db()
    assert request_row.consumed_at == first


def test_a_worker_that_lost_the_run_neither_ends_nor_uses_its_requests(
    request_row, signals
):
    """The next worker of the run waits for the same answer."""
    rows = type(request_row).objects.all()
    with write_fence(TakenOver()), pytest.raises(PermissionError):
        settle_request(rows, request_row.id, status="rejected")
    settle_request(rows, request_row.id, status="approved")
    with write_fence(TakenOver()), pytest.raises(PermissionError):
        consume_request(rows, request_row.id, timezone.now())
    assert consume_request(rows, request_row.id, timezone.now())

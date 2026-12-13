"""Scheduled messages belong to their session and author and are due in order."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.harness.models.sessions import HarnessSession

pytestmark = pytest.mark.django_db


def _schedule(session, user, minutes: int, prompt: str = "Run the nightly checks"):
    return HarnessScheduledMessage.objects.create(
        session=session,
        created_by=user,
        prompt=prompt,
        send_at=timezone.now() + timedelta(minutes=minutes),
    )


def test_defaults_keep_the_session_choices_and_wait(
    harness_session: HarnessSession, provider_account_user
):
    message = _schedule(harness_session, provider_account_user, 5)
    assert (message.status, message.mode, message.model, message.skill_ids) == (
        "pending",
        "",
        "",
        [],
    )
    assert "nightly" not in str(message)


def test_messages_are_ordered_by_due_time_and_go_with_the_session(
    harness_session: HarnessSession, provider_account_user
):
    later = _schedule(harness_session, provider_account_user, 10, "later")
    sooner = _schedule(harness_session, provider_account_user, 1, "sooner")
    assert list(HarnessScheduledMessage.objects.all()) == [sooner, later]
    harness_session.delete()
    assert not HarnessScheduledMessage.objects.exists()

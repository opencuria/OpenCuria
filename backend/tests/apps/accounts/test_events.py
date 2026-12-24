"""Sign-in events for the apps built on accounts."""

from __future__ import annotations

import uuid

import pytest
from structlog.testing import capture_logs

from apps.accounts.events import login_sessions_ended, publish_login_sessions_ended


@pytest.mark.django_db
def test_a_failing_receiver_never_fails_the_sign_out() -> None:
    ended = [uuid.uuid4()]
    heard: list[list[uuid.UUID]] = []

    def fail(**_signal: object) -> None:
        raise RuntimeError("database is locked")

    def receive(*, session_ids: list[uuid.UUID], **_signal: object) -> None:
        heard.append(session_ids)

    login_sessions_ended.connect(fail)
    login_sessions_ended.connect(receive)
    try:
        with capture_logs() as logs:
            publish_login_sessions_ended(ended)
    finally:
        login_sessions_ended.disconnect(fail)
        login_sessions_ended.disconnect(receive)
    assert heard == [ended]
    assert [entry["event"] for entry in logs] == [
        "login_sessions_ended_receiver_failed"
    ]

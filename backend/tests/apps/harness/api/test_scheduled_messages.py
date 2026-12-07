"""REST endpoints for messages scheduled into a harness session."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone

from apps.accounts.models import APIKeyPermission
from apps.harness.api import common as harness_api
from apps.harness.api import conversations as conversations_api
from apps.harness.api import scheduled_messages as scheduled_messages_api
from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.harness.models.sessions import HarnessSession
from apps.harness.scheduled_messages.service import (
    FRONTEND_EVENT_SCHEDULED_MESSAGES,
    ScheduledMessageService,
)
from common.exceptions import ConflictError
from tests.apps.harness.scheduled_messages.schedule_fixtures import (
    FakeDelivery,
    scheduling_setup,
)
from tests.apps.harness.support.helpers import api_client
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db(transaction=True)
served = served_by(scheduled_messages_api, conversations_api)


RUN = [APIKeyPermission.HARNESS_RUN.value]


READ = [APIKeyPermission.HARNESS_READ.value]


@pytest.fixture
def setup(db):
    return scheduling_setup()


@pytest.fixture
def events(monkeypatch):
    """Record published snapshots instead of fanning out over Socket.IO."""
    published: list[tuple[str, dict[str, Any], str]] = []

    async def emit(event: str, data: dict[str, Any], workspace_id: str) -> None:
        published.append((event, data, workspace_id))

    monkeypatch.setattr(
        harness_api,
        "scheduled_message_service",
        lambda: ScheduledMessageService(emit=emit),
    )
    return published


def _schedule(client: Client, session: HarnessSession, **payload: Any):
    body = {
        "prompt": "Check the deploy",
        "send_at": (timezone.now() + timedelta(hours=1)).isoformat(),
        **payload,
    }
    return client.post(
        f"/api/v1/harness/sessions/{session.id}/scheduled-messages",
        data=json.dumps(body),
        content_type="application/json",
    )


def test_schedule_lists_in_timeline_reschedules_and_withdraws(setup, events):
    """The full lifecycle publishes a snapshot after every change."""
    client = api_client(setup.owner, setup.org, RUN + READ)
    created = _schedule(client, setup.session, prompt="  Check the deploy  ")
    assert created.status_code == 201, created.content[:500]
    body = created.json()
    assert body["content"] == "Check the deploy"
    assert body["status"] == "pending"
    assert events[-1][0] == FRONTEND_EVENT_SCHEDULED_MESSAGES
    assert events[-1][2] == str(setup.workspace.id)
    assert [row["id"] for row in events[-1][1]["messages"]] == [body["id"]]

    timeline = client.get(f"/api/v1/harness/sessions/{setup.session.id}/timeline")
    assert timeline.status_code == 200
    assert [row["id"] for row in timeline.json()["scheduled_messages"]] == [body["id"]]

    url = f"/api/v1/harness/sessions/{setup.session.id}/scheduled-messages/{body['id']}"
    later = timezone.now() + timedelta(days=2)
    moved = client.patch(
        url,
        data=json.dumps({"send_at": later.isoformat()}),
        content_type="application/json",
    )
    assert moved.status_code == 200, moved.content[:500]
    assert moved.json()["send_at"].startswith(later.strftime("%Y-%m-%dT%H:%M"))

    withdrawn = client.delete(url)
    assert withdrawn.status_code == 200
    assert withdrawn.json()["content"] == "Check the deploy"
    assert events[-1][1]["messages"] == []
    assert client.delete(url).status_code == 404


def test_schedule_validates_text_time_target_and_limit(setup, events, monkeypatch):
    """Empty text, past or far times, subagent chats and full chats are refused."""
    client = api_client(setup.owner, setup.org, RUN)
    assert _schedule(client, setup.session, prompt="   ").status_code == 400
    past = (timezone.now() - timedelta(minutes=1)).isoformat()
    assert _schedule(client, setup.session, send_at=past).status_code == 400
    far = (timezone.now() + timedelta(days=400)).isoformat()
    assert _schedule(client, setup.session, send_at=far).status_code == 400
    assert _schedule(client, setup.session, mode="ask").status_code == 400
    child = HarnessSession.objects.create(
        workspace=setup.workspace,
        organization_id=setup.org.id,
        created_by=setup.owner,
        parent=setup.session,
    )
    assert _schedule(client, child).status_code == 400

    monkeypatch.setattr(
        "apps.harness.scheduled_messages.service.MAX_SCHEDULED_PER_SESSION", 1
    )
    assert _schedule(client, setup.session).status_code == 201
    full = _schedule(client, setup.session)
    assert full.status_code == 409
    assert full.json()["code"] == "scheduled_messages_full"


def test_schedule_enforces_scope_key_permission_and_engine_owner(setup, events):
    """Strangers see nothing, read-only keys cannot write, engines stay personal."""
    stranger = api_client(setup.stranger, setup.org, RUN)
    assert _schedule(stranger, setup.session).status_code == 404
    read_only = api_client(setup.owner, setup.org, READ)
    assert _schedule(read_only, setup.session).status_code == 403
    external = HarnessSession.objects.create(
        workspace=setup.workspace,
        organization_id=setup.org.id,
        created_by=setup.stranger,
        harness_id="claude",
    )
    owner = api_client(setup.owner, setup.org, RUN)
    assert _schedule(owner, external).status_code == 403
    assert not HarnessScheduledMessage.objects.exists()


@pytest.mark.parametrize("running", [False, True])
def test_send_now_starts_a_turn_or_steers_the_running_one(
    setup, events, monkeypatch, running
):
    """Send now delivers like a typed message and removes the scheduled row."""
    delivery = FakeDelivery(running=running)
    monkeypatch.setattr(harness_api, "resolve_harness_service", lambda: delivery)
    client = api_client(setup.owner, setup.org, RUN)
    created = _schedule(client, setup.session, prompt="Run the tests").json()

    sent = client.post(
        f"/api/v1/harness/sessions/{setup.session.id}"
        f"/scheduled-messages/{created['id']}/send"
    )

    assert sent.status_code == 202, sent.content[:500]
    if running:
        assert delivery.steers == [("Run the tests", setup.owner.id)]
        assert delivery.starts == []
    else:
        assert delivery.steers == []
        assert [
            (prompt, kwargs["user_id"]) for _, prompt, kwargs in delivery.starts
        ] == [("Run the tests", setup.owner.id)]
    assert not HarnessScheduledMessage.objects.exists()
    statuses = [[row["status"] for row in data["messages"]] for _, data, _ in events]
    assert statuses[-2:] == [["sending"], []]


def test_failed_send_now_keeps_the_message_with_its_reason(setup, events, monkeypatch):
    """A refused delivery answers with the error and leaves a retryable row."""
    delivery = FakeDelivery(start_error=ConflictError("Workspace is not running"))
    monkeypatch.setattr(harness_api, "resolve_harness_service", lambda: delivery)
    client = api_client(setup.owner, setup.org, RUN)
    created = _schedule(client, setup.session).json()
    url = (
        f"/api/v1/harness/sessions/{setup.session.id}"
        f"/scheduled-messages/{created['id']}"
    )

    failed = client.post(f"{url}/send")

    assert failed.status_code == 409
    row = HarnessScheduledMessage.objects.get(pk=created["id"])
    assert row.status == HarnessScheduledMessage.Status.FAILED
    assert row.error == "Workspace is not running"
    assert events[-1][1]["messages"][0]["error"] == "Workspace is not running"

    # Failed messages can be retried, and retried messages are delivered once.
    assert client.post(f"{url}/send").status_code == 202
    assert len(delivery.starts) == 1
    assert client.post(f"{url}/send").status_code == 404


def test_a_message_being_sent_cannot_change(setup, events):
    """Rescheduling, withdrawing or resending a fenced message is a conflict."""
    client = api_client(setup.owner, setup.org, RUN)
    created = _schedule(client, setup.session).json()
    HarnessScheduledMessage.objects.filter(pk=created["id"]).update(
        status=HarnessScheduledMessage.Status.SENDING, claimed_at=timezone.now()
    )
    url = (
        f"/api/v1/harness/sessions/{setup.session.id}"
        f"/scheduled-messages/{created['id']}"
    )
    later = (timezone.now() + timedelta(hours=3)).isoformat()
    moved = client.patch(
        url, data=json.dumps({"send_at": later}), content_type="application/json"
    )
    assert moved.status_code == 409
    assert moved.json()["code"] == "scheduled_message_sending"
    assert client.delete(url).status_code == 409
    assert client.post(f"{url}/send").status_code == 409


def _message_url(session: HarnessSession, message_id: object) -> str:
    return f"/api/v1/harness/sessions/{session.id}/scheduled-messages/{message_id}"


def _patch(client: Client, url: str, send_at: object) -> Any:
    return client.patch(
        url,
        data=json.dumps({"send_at": str(send_at)}),
        content_type="application/json",
    )


def test_unknown_messages_are_not_found(setup, events) -> None:
    client = api_client(setup.owner, setup.org, RUN)
    url = _message_url(setup.session, uuid.uuid4())
    later = (timezone.now() + timedelta(hours=2)).isoformat()
    assert _patch(client, url, later).status_code == 404
    assert client.delete(url).status_code == 404
    assert client.post(f"{url}/send").status_code == 404


def test_changes_need_the_run_permission_and_the_owner(setup, events) -> None:
    owner = api_client(setup.owner, setup.org, RUN)
    created = _schedule(owner, setup.session).json()
    url = _message_url(setup.session, created["id"])
    later = (timezone.now() + timedelta(hours=2)).isoformat()
    read_only = api_client(setup.owner, setup.org, READ)
    stranger = api_client(setup.stranger, setup.org, RUN)
    for client, status in ((read_only, 403), (stranger, 404)):
        assert _patch(client, url, later).status_code == status
        assert client.delete(url).status_code == status
        assert client.post(f"{url}/send").status_code == status
    assert HarnessScheduledMessage.objects.filter(pk=created["id"]).exists()


def test_rescheduling_into_the_past_is_refused(setup, events) -> None:
    client = api_client(setup.owner, setup.org, RUN)
    created = _schedule(client, setup.session).json()
    url = _message_url(setup.session, created["id"])
    past = (timezone.now() - timedelta(minutes=5)).isoformat()
    refused = _patch(client, url, past)
    assert refused.status_code == 400
    assert refused.json()["code"] == "validation_error"


def test_other_users_engine_chats_stay_theirs(setup, events) -> None:
    """A personal external engine chat is changed only by its owner."""
    external = HarnessSession.objects.create(
        workspace=setup.workspace,
        organization_id=setup.org.id,
        created_by=setup.stranger,
        harness_id="claude",
    )
    row = HarnessScheduledMessage.objects.create(
        session=external,
        created_by=setup.stranger,
        prompt="Theirs",
        send_at=timezone.now() + timedelta(hours=1),
    )
    owner = api_client(setup.owner, setup.org, RUN)
    url = _message_url(external, row.id)
    later = (timezone.now() + timedelta(hours=2)).isoformat()
    assert _patch(owner, url, later).status_code == 403
    assert owner.delete(url).status_code == 403
    assert owner.post(f"{url}/send").status_code == 403
    row.refresh_from_db()
    assert row.status == HarnessScheduledMessage.Status.PENDING

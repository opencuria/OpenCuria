"""Harness session steering REST contracts."""

from __future__ import annotations

import json

import pytest

from apps.accounts.models import APIKeyPermission
from apps.harness.api import conversations as conversations_api
from apps.harness.api import sessions as sessions_api
from apps.harness.contracts.runs import NewSession
from apps.harness.contracts.steering import SteeringChannel
from tests.apps.harness.support.helpers import api_client
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db(transaction=True)
served = served_by(sessions_api, conversations_api)

READ = [APIKeyPermission.HARNESS_READ.value]
RUN = [APIKeyPermission.HARNESS_RUN.value]


@pytest.fixture
def active_run(fake_harness_service, busy_run):
    """Pretend a run is active for a session so steers can be queued."""

    async def _deliver(_entries):
        return None

    def _start(session):
        channel = SteeringChannel(deliver=_deliver)
        busy_run(fake_harness_service, session.id)
        fake_harness_service.run_registry.attach_context(
            str(session.id), {"steering": channel}
        )
        return channel

    return _start


def test_steer_queues_message_for_active_run(
    api_setup, fake_harness_service, active_run
):
    """POST .../steer queues, lists in the timeline, and can be withdrawn."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="seed",
        ),
    )
    channel = active_run(session)
    client = api_client(
        user=api_setup["owner"],
        org=api_setup["org"],
        permissions=RUN + READ,
    )
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/steer",
        data=json.dumps({"prompt": "  also add tests  "}),
        content_type="application/json",
    )
    assert response.status_code == 202, response.content[:500]
    body = response.json()
    assert body["content"] == "also add tests"
    assert [entry.id for entry in channel.pending()] == [body["id"]]

    listed = client.get(f"/api/v1/harness/sessions/{session.id}/timeline")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["steers"]] == [body["id"]]

    steer_url = f"/api/v1/harness/sessions/{session.id}/steer/{body['id']}"
    withdrawn = client.delete(steer_url)
    assert withdrawn.status_code == 200
    assert withdrawn.json()["content"] == "also add tests"
    assert channel.pending() == []
    assert client.delete(steer_url).status_code == 404


def test_steer_without_active_run_is_409(api_setup, fake_harness_service):
    """An idle session cannot be steered; clients fall back to /message."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="seed",
        ),
    )
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/steer",
        data=json.dumps({"prompt": "hello?"}),
        content_type="application/json",
    )
    assert response.status_code == 409
    assert response.json()["code"] == "no_active_run"


def test_steer_rejects_empty_subagent_foreign_and_read_only_keys(
    api_setup, fake_harness_service, active_run
):
    """Validation, scope and key permission are enforced like /message."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="seed",
        ),
    )
    child = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="child",
            parent_id=session.id,
        ),
    )
    active_run(session)
    owner = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)

    def steer(client, target, prompt="hi"):
        return client.post(
            f"/api/v1/harness/sessions/{target.id}/steer",
            data=json.dumps({"prompt": prompt}),
            content_type="application/json",
        )

    assert steer(owner, session, "   ").status_code == 400
    assert steer(owner, child).status_code == 400
    stranger = api_client(
        user=api_setup["stranger"], org=api_setup["org"], permissions=RUN
    )
    assert steer(stranger, session).status_code == 404
    read_only = api_client(
        user=api_setup["owner"], org=api_setup["org"], permissions=READ
    )
    assert steer(read_only, session).status_code == 403

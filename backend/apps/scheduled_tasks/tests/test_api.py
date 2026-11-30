from __future__ import annotations

import uuid

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.enums import RunnerStatus, WorkspaceStatus
from apps.runners.models.runners import Runner
from apps.runners.tests.factories import create_workspace
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from common.utils import generate_api_token, hash_token


@pytest.fixture
def schedule_api_setup(db):
    user_model = get_user_model()
    org = Organization.objects.create(
        name="Scheduled API", slug=f"scheduled-api-{uuid.uuid4().hex}"
    )
    owner = user_model.objects.create_user(
        email=f"schedule-{uuid.uuid4().hex}@example.com", password="secret"
    )
    stranger = user_model.objects.create_user(
        email=f"schedule-other-{uuid.uuid4().hex}@example.com", password="secret"
    )
    Membership.objects.create(user=owner, organization=org, role=MembershipRole.MEMBER)
    Membership.objects.create(
        user=stranger, organization=org, role=MembershipRole.MEMBER
    )
    runner = Runner.objects.create(
        organization=org, api_token_hash=uuid.uuid4().hex, status=RunnerStatus.ONLINE
    )
    workspace = create_workspace(
        runner=runner,
        created_by=owner,
        name="owner workspace",
        status=WorkspaceStatus.RUNNING,
    )
    return org, owner, stranger, workspace


def schedule_client(user, organization, permissions):
    token = generate_api_token()
    APIKey.objects.create(
        user=user,
        name="scheduled test",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=permissions,
    )
    return Client(HTTP_X_API_KEY=token, HTTP_X_ORGANIZATION_ID=str(organization.id))


@pytest.mark.parametrize("status", ScheduledTaskRun.Status.values)
def test_task_endpoints_report_dispatch_state(schedule_api_setup, status):
    from django.utils import timezone

    org, owner, stranger, workspace = schedule_api_setup
    task = ScheduledTask.objects.create(
        organization=org,
        owner=owner,
        workspace=workspace,
        name="Once",
        prompt="Check",
        recurrence="once",
        run_date=timezone.now().date(),
        local_time="09:00",
        timezone_name="UTC",
        enabled=False,
        next_run_at=timezone.now(),
    )
    run = ScheduledTaskRun.objects.create(
        scheduled_task=task,
        scheduled_for=timezone.now(),
        status=status,
    )
    # A newer skip must not hide an older active dispatch.
    ScheduledTaskRun.objects.create(
        scheduled_task=task,
        scheduled_for=timezone.now(),
        status=ScheduledTaskRun.Status.SKIPPED,
        trigger="manual",
    )
    client = schedule_client(owner, org, [APIKeyPermission.HARNESS_READ.value])
    running = status in {"claimed", "running"}
    assert client.get("/api/v1/scheduled-tasks/").json()[0]["is_running"] is running
    detail = client.get(f"/api/v1/scheduled-tasks/{task.id}/").json()
    assert detail["is_running"] is running
    if running:
        run.status = ScheduledTaskRun.Status.ERROR
        run.save(update_fields=["status"])
        assert client.get("/api/v1/scheduled-tasks/").json()[0]["is_running"] is False
    outsider = schedule_client(stranger, org, [APIKeyPermission.HARNESS_READ.value])
    assert outsider.get("/api/v1/scheduled-tasks/").json() == []


def test_create_list_and_pause_schedule_owner_scoped(schedule_api_setup, monkeypatch):
    from apps.harness.harness_service import HarnessService

    monkeypatch.setattr(
        HarnessService,
        "validate_provider_for_run",
        lambda self, organization_id, session, provider=None: "openrouter/test",
    )
    org, owner, stranger, workspace = schedule_api_setup
    client = schedule_client(
        owner,
        org,
        [APIKeyPermission.HARNESS_READ.value, APIKeyPermission.HARNESS_RUN.value],
    )
    response = client.post(
        "/api/v1/scheduled-tasks/",
        data={
            "name": "Daily review",
            "workspace_id": str(workspace.id),
            "prompt": "Review changes",
            "recurrence": "weekly",
            "weekdays": [0, 2, 4],
            "local_time": "09:15",
            "timezone_name": "America/New_York",
        },
        content_type="application/json",
    )
    assert response.status_code == 201, response.content
    task = response.json()
    assert task["weekdays"] == [0, 2, 4]
    assert task["timezone_name"] == "America/New_York"
    assert client.get("/api/v1/scheduled-tasks/").json()[0]["id"] == task["id"]

    stranger_client = schedule_client(
        stranger, org, [APIKeyPermission.HARNESS_READ.value]
    )
    assert stranger_client.get("/api/v1/scheduled-tasks/").json() == []
    assert (
        stranger_client.get(f"/api/v1/scheduled-tasks/{task['id']}/").status_code == 404
    )

    paused = client.patch(
        f"/api/v1/scheduled-tasks/{task['id']}/",
        data={"enabled": False},
        content_type="application/json",
    )
    assert paused.status_code == 200, paused.content
    assert paused.json()["enabled"] is False


def test_patch_moves_schedule_to_another_owned_workspace(
    schedule_api_setup, monkeypatch
):
    from apps.harness.harness_service import HarnessService

    monkeypatch.setattr(
        HarnessService,
        "validate_provider_for_run",
        lambda self, organization_id, session, provider=None: "openrouter/test",
    )
    org, owner, stranger, workspace = schedule_api_setup
    other = create_workspace(
        runner=workspace.runner,
        created_by=owner,
        name="second workspace",
        status=WorkspaceStatus.RUNNING,
    )
    foreign = create_workspace(
        runner=workspace.runner,
        created_by=stranger,
        name="foreign workspace",
        status=WorkspaceStatus.RUNNING,
    )
    client = schedule_client(
        owner,
        org,
        [APIKeyPermission.HARNESS_READ.value, APIKeyPermission.HARNESS_RUN.value],
    )
    created = client.post(
        "/api/v1/scheduled-tasks/",
        data={
            "name": "Daily review",
            "workspace_id": str(workspace.id),
            "prompt": "Review changes",
        },
        content_type="application/json",
    )
    assert created.status_code == 201, created.content
    url = f"/api/v1/scheduled-tasks/{created.json()['id']}/"

    moved = client.patch(
        url, data={"workspace_id": str(other.id)}, content_type="application/json"
    )
    assert moved.status_code == 200, moved.content
    assert moved.json()["workspace_id"] == str(other.id)
    assert client.get(url).json()["workspace_id"] == str(other.id)

    denied = client.patch(
        url, data={"workspace_id": str(foreign.id)}, content_type="application/json"
    )
    assert denied.status_code == 404, denied.content
    assert client.get(url).json()["workspace_id"] == str(other.id)


def test_once_schedule_round_trips_and_rejects_past_or_missing_date(
    schedule_api_setup, monkeypatch
):
    from datetime import date, datetime, timedelta, timezone

    from apps.harness.harness_service import HarnessService

    monkeypatch.setattr(
        HarnessService,
        "validate_provider_for_run",
        lambda self, organization_id, session, provider=None: "openrouter/test",
    )
    org, owner, _, workspace = schedule_api_setup
    client = schedule_client(
        owner,
        org,
        [APIKeyPermission.HARNESS_READ.value, APIKeyPermission.HARNESS_RUN.value],
    )
    run_date = date.today() + timedelta(days=7)
    payload = {
        "name": "Release check",
        "workspace_id": str(workspace.id),
        "prompt": "Check the release",
        "recurrence": "once",
        "run_date": run_date.isoformat(),
        "local_time": "16:45",
        "timezone_name": "UTC",
    }
    created = client.post(
        "/api/v1/scheduled-tasks/", data=payload, content_type="application/json"
    )
    assert created.status_code == 201, created.content
    task = created.json()
    assert (task["recurrence"], task["run_date"], task["local_time"]) == (
        "once",
        run_date.isoformat(),
        "16:45",
    )
    assert datetime.fromisoformat(task["next_run_at"]) == datetime(
        run_date.year, run_date.month, run_date.day, 16, 45, tzinfo=timezone.utc
    )

    past = client.post(
        "/api/v1/scheduled-tasks/",
        data={**payload, "run_date": "2020-01-01"},
        content_type="application/json",
    )
    assert past.status_code == 400, past.content
    assert "future" in past.json()["detail"]
    missing = client.post(
        "/api/v1/scheduled-tasks/",
        data={key: value for key, value in payload.items() if key != "run_date"},
        content_type="application/json",
    )
    assert missing.status_code == 400, missing.content

    url = f"/api/v1/scheduled-tasks/{task['id']}/"
    moved = client.patch(
        url, data={"run_date": "2020-01-01"}, content_type="application/json"
    )
    assert moved.status_code == 400, moved.content
    daily = client.patch(
        url, data={"recurrence": "daily"}, content_type="application/json"
    )
    assert daily.status_code == 200, daily.content
    assert (daily.json()["recurrence"], daily.json()["run_date"]) == ("daily", None)


def test_create_requires_harness_run_permission(schedule_api_setup):
    org, owner, _, workspace = schedule_api_setup
    client = schedule_client(owner, org, [APIKeyPermission.HARNESS_READ.value])
    response = client.post(
        "/api/v1/scheduled-tasks/",
        data={
            "name": "Daily review",
            "workspace_id": str(workspace.id),
            "prompt": "Review changes",
            "local_time": "09:15",
            "timezone_name": "UTC",
        },
        content_type="application/json",
    )
    assert response.status_code == 403


def test_history_and_missing_org_header_are_mapped(schedule_api_setup, monkeypatch):
    from apps.harness.harness_service import HarnessService

    monkeypatch.setattr(
        HarnessService,
        "validate_provider_for_run",
        lambda self, organization_id, session, provider=None: "openrouter/test",
    )
    org, owner, _, workspace = schedule_api_setup
    client = schedule_client(
        owner,
        org,
        [APIKeyPermission.HARNESS_READ.value, APIKeyPermission.HARNESS_RUN.value],
    )
    created = client.post(
        "/api/v1/scheduled-tasks/",
        data={
            "name": "history",
            "workspace_id": str(workspace.id),
            "prompt": "Inspect",
            "local_time": "09:00",
            "timezone_name": "UTC",
        },
        content_type="application/json",
    )
    assert created.status_code == 201
    task_id = created.json()["id"]
    assert client.get(f"/api/v1/scheduled-tasks/{task_id}/runs/").status_code == 200
    assert (
        client.get(
            "/api/v1/scheduled-tasks/", **{"HTTP_X_ORGANIZATION_ID": ""}
        ).status_code
        == 400
    )
    assert (
        client.patch(
            f"/api/v1/scheduled-tasks/{uuid.uuid4()}/",
            data={"enabled": False},
            content_type="application/json",
        ).status_code
        == 404
    )

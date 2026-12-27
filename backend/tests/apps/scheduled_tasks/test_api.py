from __future__ import annotations

import uuid

import pytest
from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission
from apps.harness.models.sessions import HarnessSession
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from apps.scheduled_tasks import api as scheduled_tasks_api
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.repositories.tasks import ScheduledTaskRepository
from common.utils import generate_api_token, hash_token
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceSharing
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_workspace
from tests.support.routes import served_by

served = served_by(scheduled_tasks_api)


@pytest.fixture
def schedule_api_setup(db):
    org = Organization.objects.create(
        name="Scheduled API", slug=f"scheduled-api-{uuid.uuid4().hex}"
    )
    owner = create_user(f"schedule-{uuid.uuid4().hex}@example.com", password="secret")
    stranger = create_user(
        f"schedule-other-{uuid.uuid4().hex}@example.com", password="secret"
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
    from apps.harness.services import HarnessService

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


@pytest.fixture
def repeats(schedule_api_setup, monkeypatch):
    """Create the same one-time task as often as asked, at the given time."""
    from apps.harness.services import HarnessService

    monkeypatch.setattr(
        HarnessService,
        "validate_provider_for_run",
        lambda self, organization_id, session, provider=None: "openrouter/test",
    )
    org, owner, _, workspace = schedule_api_setup
    client = schedule_client(owner, org, [APIKeyPermission.HARNESS_RUN.value])
    message_id = str(uuid.uuid4())

    def create(local_time: str = "09:15", **values: object):
        return client.post(
            "/api/v1/scheduled-tasks/",
            data={
                "name": "Later",
                "workspace_id": str(workspace.id),
                "prompt": "Review changes",
                "recurrence": "once",
                "run_date": "2099-01-01",
                "local_time": local_time,
                "client_message_id": message_id,
                **values,
            },
            content_type="application/json",
        )

    return create


def test_a_repeated_creation_keeps_one_task_at_the_time_asked_last(repeats) -> None:
    first, again = repeats(), repeats()
    assert (first.status_code, again.status_code) == (201, 201), first.content
    assert again.json() | {"updated_at": ""} == first.json() | {"updated_at": ""}
    moved = repeats("10:30")
    assert (moved.json()["id"], moved.json()["local_time"]) == (
        first.json()["id"],
        "10:30",
    )
    assert ScheduledTask.objects.count() == 1
    another = repeats(client_message_id=str(uuid.uuid4()))
    unnamed = [repeats(client_message_id=None) for _ in range(2)]
    ids = {first.json()["id"], *(task.json()["id"] for task in (another, *unnamed))}
    assert len(ids) == ScheduledTask.objects.count() == 4


def test_a_repeated_creation_takes_what_was_edited_since(repeats) -> None:
    """The user corrected the text after the first answer got lost."""
    first = repeats()
    edited = repeats(prompt="Check the logs instead", name="Logs")
    assert edited.status_code == 201, edited.content
    task = ScheduledTask.objects.get()
    assert (str(task.id), task.prompt, task.name) == (
        first.json()["id"],
        "Check the logs instead",
        "Logs",
    )


def test_a_task_whose_time_comes_during_the_repeat_is_not_moved(
    repeats, monkeypatch
) -> None:
    """It would run a second time at the new time."""
    assert repeats().status_code == 201
    read = ScheduledTaskRepository.get_for_owner

    def read_just_before_it_runs(*args, **kwargs):
        task = read(*args, **kwargs)
        assert task is not None
        assert ScheduledTaskRepository.claim(
            task, scheduled_for=task.next_run_at, next_run_at=None
        )
        return task

    monkeypatch.setattr(
        ScheduledTaskRepository, "get_for_owner", staticmethod(read_just_before_it_runs)
    )
    refused = repeats("10:30")
    assert (refused.status_code, refused.json()["code"]) == (
        409,
        "message_already_sent",
    )
    assert not ScheduledTask.objects.get().enabled


@pytest.mark.parametrize("since", [{"enabled": False}, {"is_deleted": True}])
def test_a_task_that_ran_or_was_deleted_is_not_created_again(repeats, since) -> None:
    assert repeats().status_code == 201
    ScheduledTask.objects.update(**since)
    refused = repeats()
    assert (refused.status_code, refused.json()["code"]) == (
        409,
        "message_already_sent",
    )
    assert ScheduledTask.objects.count() == 1


def test_a_message_that_started_a_chat_is_not_scheduled_as_well(
    repeats, schedule_api_setup
) -> None:
    """Its sender saw no answer and chose "Send later" for the same text."""
    org, owner, _, workspace = schedule_api_setup
    message_id = uuid.uuid4()
    HarnessSession.objects.create(
        id=uuid.uuid5(workspace.id, f"{owner.id}:{message_id}"),
        workspace_id=workspace.id,
        organization_id=org.id,
    )
    refused = repeats(client_message_id=str(message_id))
    assert (refused.status_code, refused.json()["code"]) == (
        409,
        "message_already_sent",
    )
    assert not ScheduledTask.objects.exists()


def test_the_message_id_of_one_member_never_finds_the_task_of_another(
    repeats, schedule_api_setup
) -> None:
    mine = repeats().json()["id"]
    _, _, stranger, workspace = schedule_api_setup
    Workspace.objects.filter(id=workspace.id).update(created_by=stranger)
    APIKey.objects.update(user=stranger)
    theirs = repeats()
    assert theirs.status_code == 201, theirs.content
    assert theirs.json()["id"] != mine


def test_patch_moves_schedule_to_another_owned_workspace(
    schedule_api_setup, monkeypatch
):
    from apps.harness.services import HarnessService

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


@pytest.mark.parametrize(
    ("sharing", "status"),
    [
        (WorkspaceSharing.PRIVATE, 404),
        (WorkspaceSharing.PREVIEWS, 404),
        (WorkspaceSharing.USE, 201),
        (WorkspaceSharing.MANAGE, 201),
    ],
)
def test_members_schedule_work_in_workspaces_shared_for_use(
    schedule_api_setup, monkeypatch, sharing, status
):
    from apps.harness.services import HarnessService

    monkeypatch.setattr(
        HarnessService,
        "validate_provider_for_run",
        lambda self, organization_id, session, provider=None: "openrouter/test",
    )
    org, _owner, member, workspace = schedule_api_setup
    Workspace.objects.filter(id=workspace.id).update(sharing=sharing)
    client = schedule_client(
        member,
        org,
        [APIKeyPermission.HARNESS_READ.value, APIKeyPermission.HARNESS_RUN.value],
    )

    response = client.post(
        "/api/v1/scheduled-tasks/",
        data={
            "name": "Member review",
            "workspace_id": str(workspace.id),
            "prompt": "Review changes",
        },
        content_type="application/json",
    )

    assert response.status_code == status, response.content
    tasks = ScheduledTask.objects.filter(workspace_id=workspace.id)
    assert list(tasks.values_list("owner_id", flat=True)) == (
        [member.id] if status == 201 else []
    )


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
    from apps.harness.services import HarnessService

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
        client.get("/api/v1/scheduled-tasks/", HTTP_X_ORGANIZATION_ID="").status_code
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

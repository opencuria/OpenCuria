"""Instance runners over REST: every organization uses them, instance admins manage."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import APIKeyPermission
from apps.organizations.models import MembershipRole
from apps.runners.api import runners as runners_api
from apps.runners.models.runners import Runner, RunnerSystemMetrics
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    api_client,
    create_built_image,
    create_image,
    create_member,
    create_org,
    create_runner,
    create_user,
    create_workspace,
)
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(runners_api)
RUNNERS = [APIKeyPermission.RUNNERS_READ, APIKeyPermission.RUNNERS_WRITE]


@pytest.fixture
def instance_admin(organization):
    """A superuser who administers the instance and the organization."""
    return create_member(
        organization, create_user("root", is_superuser=True), role=MembershipRole.ADMIN
    )


@pytest.fixture
def instance_runner() -> Runner:
    """An online instance runner."""
    return create_runner(instance=True, qemu_max_vcpus=8)


def _patch(client, runner: Runner, body: dict[str, object]):
    return client.patch(
        f"/api/v1/runners/{runner.id}/",
        data=json.dumps(body),
        content_type="application/json",
    )


def test_every_organization_lists_the_instance_runners(
    runner, instance_runner, admin, organization
):
    other = create_org()
    create_runner(other)
    stranger = create_member(other)

    own = api_client(admin, organization, RUNNERS).get("/api/v1/runners/").json()
    foreign = api_client(stranger, other, RUNNERS).get("/api/v1/runners/").json()

    assert {row["id"]: row["organization_id"] for row in own} == {
        str(runner.id): str(organization.id),
        str(instance_runner.id): None,
    }
    assert str(instance_runner.id) in {row["id"] for row in foreign}
    assert str(runner.id) not in {row["id"] for row in foreign}


def test_instance_admins_register_instance_runners(instance_admin, organization):
    response = api_client(instance_admin, organization, RUNNERS).post(
        "/api/v1/runners/",
        data={"name": "shared", "instance": True},
        content_type="application/json",
    )

    assert response.status_code == 201
    assert Runner.objects.get(id=response.json()["id"]).organization_id is None


def test_org_admins_cannot_register_instance_runners(admin, organization):
    response = api_client(admin, organization, RUNNERS).post(
        "/api/v1/runners/",
        data={"name": "shared", "instance": True},
        content_type="application/json",
    )

    assert response.status_code == 403
    assert not Runner.objects.filter(name="shared").exists()


def test_org_admins_use_but_do_not_manage_instance_runners(
    instance_runner, admin, organization, disconnect
):
    client = api_client(admin, organization, RUNNERS)
    base = f"/api/v1/runners/{instance_runner.id}/"

    assert client.get(base + "metrics/latest/").status_code == 200
    assert _patch(client, instance_runner, {"qemu_max_vcpus": 4}).status_code == 403
    assert client.post(base + "rotate-token/").status_code == 403
    assert client.delete(base).status_code == 403
    assert client.get(base + "storage/").status_code == 403
    assert client.post(base + "storage/refresh/").status_code == 403
    instance_runner.refresh_from_db()
    assert instance_runner.qemu_max_vcpus == 8
    disconnect.assert_not_awaited()


def test_instance_admins_manage_instance_runners(
    instance_runner, instance_admin, organization, disconnect
):
    client = api_client(instance_admin, organization, RUNNERS)

    response = _patch(client, instance_runner, {"qemu_max_vcpus": 4})
    storage = client.get(f"/api/v1/runners/{instance_runner.id}/storage/")

    assert response.status_code == 200
    assert response.json()["organization_id"] is None
    instance_runner.refresh_from_db()
    assert instance_runner.qemu_max_vcpus == 4
    assert storage.status_code == 200
    assert client.delete(f"/api/v1/runners/{instance_runner.id}/").status_code == 204
    assert not Runner.objects.filter(id=instance_runner.id).exists()


def test_instance_admins_share_an_org_runner_and_take_it_back(
    runner, instance_admin, organization, user
):
    create_workspace(runner=runner, created_by=user)
    client = api_client(instance_admin, organization, RUNNERS)

    shared = _patch(client, runner, {"instance": True})
    returned = _patch(client, runner, {"instance": False})

    assert shared.status_code == 200
    assert shared.json()["organization_id"] is None
    assert returned.status_code == 200
    assert returned.json()["organization_id"] == str(organization.id)


def test_org_admins_cannot_share_their_runner(runner, admin, organization):
    response = _patch(
        api_client(admin, organization, RUNNERS), runner, {"instance": True}
    )

    assert response.status_code == 403
    runner.refresh_from_db()
    assert runner.organization_id == organization.id


def test_a_runner_other_organizations_use_stays_an_instance_runner(
    instance_runner, instance_admin, organization
):
    other = create_org()
    create_workspace(
        runner=instance_runner, organization=other, created_by=create_member(other)
    )

    response = _patch(
        api_client(instance_admin, organization, RUNNERS),
        instance_runner,
        {"instance": False, "qemu_max_vcpus": 4},
    )

    assert response.status_code == 409
    assert response.json()["code"] == "runner_in_use"
    instance_runner.refresh_from_db()
    assert instance_runner.organization_id is None
    # Nothing of the refused change is written.
    assert instance_runner.qemu_max_vcpus == 8


def test_other_organizations_images_on_a_runner_block_taking_it(
    instance_runner, instance_admin, organization
):
    other = create_org()
    create_image(instance_runner, create_member(other), organization=other)

    response = _patch(
        api_client(instance_admin, organization, RUNNERS),
        instance_runner,
        {"instance": False},
    )

    assert response.status_code == 409


def test_deleted_workspaces_of_others_do_not_block_taking_a_runner(
    instance_runner, instance_admin, organization
):
    other = create_org()
    create_workspace(
        runner=instance_runner,
        organization=other,
        created_by=create_member(other),
        status=WorkspaceStatus.DELETED,
        # A global recipe's build: the instance's, no other organization's.
        base_image_instance=create_built_image(instance_runner),
    )

    response = _patch(
        api_client(instance_admin, organization, RUNNERS),
        instance_runner,
        {"instance": False},
    )

    assert response.status_code == 200
    instance_runner.refresh_from_db()
    assert instance_runner.organization_id == organization.id


def test_org_admins_see_only_their_organizations_vms_on_an_instance_runner(
    instance_runner, admin, colleague, instance_admin, organization
):
    own = create_workspace(
        runner=instance_runner, organization=organization, created_by=colleague
    )
    other = create_org()
    foreign = create_workspace(
        runner=instance_runner, organization=other, created_by=create_member(other)
    )
    RunnerSystemMetrics.objects.create(
        runner=instance_runner,
        timestamp=timezone.now() - timedelta(minutes=1),
        cpu_usage_percent=5.0,
        ram_used_bytes=1,
        ram_total_bytes=2,
        disk_used_bytes=3,
        disk_total_bytes=4,
        vm_metrics={
            str(own.id): {"cpu_usage_percent": 1.0},
            str(foreign.id): {"cpu_usage_percent": 2.0},
        },
    )
    latest = f"/api/v1/runners/{instance_runner.id}/metrics/latest/"

    def vms(user) -> set[str]:
        return set(
            api_client(user, organization, RUNNERS).get(latest).json()["vm_metrics"]
        )

    assert vms(admin) == {str(own.id)}
    assert vms(colleague) == {str(own.id)}
    assert vms(instance_admin) == {str(own.id), str(foreign.id)}

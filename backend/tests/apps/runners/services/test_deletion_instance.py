"""Deletions on instance runners: each owner deletes its own, the instance its own."""

from __future__ import annotations

import uuid

import pytest

from apps.organizations.models import MembershipRole
from apps.runners.domain.deletion import DeletionTarget
from apps.runners.models.images import ImageDeletionRequest
from apps.runners.services.deletion import DeletionService
from common.exceptions import NotFoundError
from tests.apps.runners.factories import (
    create_built_image,
    create_image,
    create_member,
    create_org,
    create_runner,
    create_user,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def instance_runner():
    return create_runner(instance=True)


@pytest.fixture
def admin(organization):
    return create_member(organization, role=MembershipRole.ADMIN)


@pytest.fixture
def instance_admin(organization):
    return create_member(organization, create_user("root", is_superuser=True))


def test_instance_admins_delete_the_instance_images(
    instance_admin, organization, instance_runner
):
    image = create_built_image(instance_runner)
    service = DeletionService()

    row = service.request(
        instance_admin, DeletionTarget(organization.id, "image", image.id)
    )

    assert ImageDeletionRequest.objects.get(pk=row["id"]).organization_id is None
    assert [r["id"] for r in service.list(instance_admin, organization.id)] == [
        row["id"]
    ]
    cancelled = service.cancel(instance_admin, organization.id, uuid.UUID(row["id"]))
    assert cancelled["phase"] == "cancelled"


def test_org_admins_neither_delete_nor_see_the_instance_images(
    admin, instance_admin, organization, instance_runner
):
    image = create_built_image(instance_runner)
    service = DeletionService()
    service.request(instance_admin, DeletionTarget(organization.id, "image", image.id))

    with pytest.raises(NotFoundError):
        service.preview(admin, DeletionTarget(organization.id, "image", image.id))
    assert service.list(admin, organization.id) == []


def test_org_admins_delete_their_captures_on_instance_runners(
    admin, organization, instance_runner
):
    capture = create_image(instance_runner, admin, organization=organization)
    assert capture.captured_image_id is not None
    line_id = capture.captured_image_id
    other = create_org()
    stranger = create_member(other, role=MembershipRole.ADMIN)
    target = DeletionTarget(organization.id, "captured_image", line_id)
    service = DeletionService()

    with pytest.raises(NotFoundError):
        service.request(
            stranger,
            DeletionTarget(other.id, "captured_image", line_id),
        )
    row = service.request(admin, target)

    assert ImageDeletionRequest.objects.get(pk=row["id"]).organization_id == (
        organization.id
    )

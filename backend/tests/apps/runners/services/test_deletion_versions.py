"""Deleting versioned images: whole lines retire, the latest goes only with the image."""

import pytest

from apps.organizations.models import Membership, MembershipRole
from apps.runners.domain.deletion import DeletionTarget
from apps.runners.models.images import ImageInstance
from apps.runners.repositories.deletion import DeletionRepository
from apps.runners.repositories.image_lines import ImageLineRepository
from apps.runners.services.deletion import DeletionService
from common.exceptions import ConflictError
from tests.apps.runners.factories import make_line

pytestmark = pytest.mark.django_db


def test_image_deletion_retires_line_and_cancel_restores(runner, user):
    line, (_v1, v2) = make_line(runner, user, ("ready", "ready"))
    plan = DeletionRepository.request(
        DeletionTarget(runner.organization_id, "captured_image", line.id), user
    )
    line.refresh_from_db()
    assert line.status == "pending_deletion"
    assert set(
        ImageInstance.objects.filter(captured_image=line).values_list(
            "status", flat=True
        )
    ) == {"pending_deletion"}
    assert ImageLineRepository.latest_for(v2) is None
    DeletionRepository.cancel(runner.organization_id, plan["id"])
    line.refresh_from_db()
    v2.refresh_from_db()
    assert line.status == "active"
    assert v2.status == "ready"


def test_latest_version_is_only_removed_with_the_image(runner, user):
    Membership.objects.create(
        user=user, organization=runner.organization, role=MembershipRole.MEMBER
    )
    _, (v1, v2) = make_line(runner, user, ("ready", "ready"))
    with pytest.raises(ConflictError, match="deleting the image"):
        DeletionService().request(
            user, DeletionTarget(runner.organization_id, "image", v2.id)
        )
    plan = DeletionService().request(
        user, DeletionTarget(runner.organization_id, "image", v1.id)
    )
    assert plan["target_id"] == str(v1.id)

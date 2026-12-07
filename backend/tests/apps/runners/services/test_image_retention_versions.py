"""Retention removes old image versions once no workspace pins them."""

import pytest

from apps.runners.models.images import CapturedImage
from apps.runners.services.image_retention import ImageRetentionService
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    make_line,
    qemu_workspace,
)

pytestmark = pytest.mark.django_db


def test_retention_keeps_latest_and_newest_and_waits_for_pins(runner, user):
    _, (v1, v2, v3, v4, _failed) = make_line(
        runner, user, ("ready", "ready", "ready", "ready", "failed")
    )
    ws = qemu_workspace(runner, user, v1)
    assert ImageRetentionService.tick() == [str(v2.id)]
    v2.refresh_from_db()
    assert v2.status == "pending_deletion"
    v1.refresh_from_db()
    assert v1.status == "ready"  # Still used, reset keeps working.
    org = runner.organization
    org.image_versions_to_keep = 1
    org.save(update_fields=["image_versions_to_keep"])
    assert ImageRetentionService.tick() == [str(v3.id)]
    ws.status = WorkspaceStatus.DELETED
    ws.save(update_fields=["status"])
    assert ImageRetentionService.tick() == [str(v1.id)]
    v4.refresh_from_db()
    assert v4.status == "ready"
    assert ImageRetentionService.tick() == []


def test_definition_generations_follow_the_same_retention(runner, user):
    from apps.runners.models.images import ImageDefinition
    from tests.apps.runners.support.workflows import finish_build, request_build

    definition = ImageDefinition.objects.create(
        name="Retained recipe",
        organization=runner.organization,
    )
    builds = [request_build(definition, runner, user) for _ in range(3)]
    for job, image, task in builds:
        assert finish_build(job, image, task)
    built = [image for _, image, _ in builds]
    job = builds[-1][0]
    org = runner.organization
    org.image_versions_to_keep = 1
    org.save(update_fields=["image_versions_to_keep"])
    assert sorted(ImageRetentionService.tick()) == sorted(str(i.id) for i in built[:2])
    job.refresh_from_db()
    assert job.current_generation_id == built[2].id


def test_line_is_finalized_once_every_version_is_gone(runner, user):
    line, (v1,) = make_line(runner, user)
    CapturedImage.objects.filter(pk=line.id).update(status="pending_deletion")
    v1.status = "deleted"
    v1.save(update_fields=["status"])
    ImageRetentionService.tick()
    line.refresh_from_db()
    assert line.status == "deleted"

"""Image deletion requests: approval, retirement, cancellation and failed retries."""

from __future__ import annotations

import uuid

import pytest

from apps.runners.domain.deletion import DeletionTarget
from apps.runners.models.images import (
    CapturedImage,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.models.workspaces import Task
from apps.runners.repositories.deletion import DeletionRepository, can_cancel
from common.exceptions import ConflictError
from tests.apps.runners.factories import make_line
from tests.apps.runners.support.workflows import observe, published_image, resource

pytestmark = pytest.mark.django_db


def _target(organization, kind: str, target_id) -> DeletionTarget:
    return DeletionTarget(
        organization_id=organization.id, kind=kind, target_id=target_id
    )


@pytest.fixture
def version(runner, user) -> ImageInstance:
    _, (old, _newer) = make_line(runner, user, ("ready", "ready"))
    return old


def test_a_deferred_request_retires_the_version_and_remembers_its_state(
    organization, user, version
):
    view = DeletionRepository.request(_target(organization, "image", version.id), user)
    plan = ImageDeletionRequest.objects.get(id=view["id"])
    stored = ImageInstance.objects.get(id=version.id)
    assert (stored.status, plan.previous) == (
        "pending_deletion",
        {f"image:{version.id}": "ready"},
    )
    assert stored.delete_requested_at is not None
    assert (view["mode"], view["can_cancel"], view["target_type"]) == (
        "deferred",
        True,
        "image",
    )
    again = DeletionRepository.request(_target(organization, "image", version.id), user)
    assert again["id"] == view["id"]
    assert ImageDeletionRequest.objects.count() == 1


def test_unknown_modes_are_refused(organization, user, version):
    with pytest.raises(ConflictError, match="deferred or force"):
        DeletionRepository.request(
            _target(organization, "image", version.id), user, mode="now"
        )


def test_force_needs_the_fingerprint_of_a_fresh_preview(organization, user, runner):
    version = published_image(runner, user)
    target = _target(organization, "image", version.id)
    with pytest.raises(ConflictError, match="matching fingerprint"):
        DeletionRepository.request(
            target,
            user,
            mode="force",
            fingerprint=DeletionRepository.preview(target)["fingerprint"],
        )  # no inventory yet: the preview is blocked
    observe(runner, [resource(version)])
    with pytest.raises(ConflictError, match="matching fingerprint"):
        DeletionRepository.request(target, user, mode="force", fingerprint="stale")
    graph = DeletionRepository.preview(target)
    view = DeletionRepository.request(
        target, user, mode="force", fingerprint=graph["fingerprint"]
    )
    assert (view["mode"], view["fingerprint"]) == ("force", graph["fingerprint"])


def test_a_deferred_request_can_be_upgraded_to_force(organization, user, runner):
    version = published_image(runner, user)
    observe(runner, [resource(version)])
    target = _target(organization, "image", version.id)
    deferred = DeletionRepository.request(target, user)
    fingerprint = DeletionRepository.preview(target)["fingerprint"]
    forced = DeletionRepository.request(
        target, user, mode="force", fingerprint=fingerprint
    )
    assert (forced["id"], forced["mode"], forced["phase"]) == (
        deferred["id"],
        "force",
        "waiting_dependency",
    )


def test_a_version_is_reserved_by_one_request_only(organization, user, runner, version):
    line = CapturedImage.objects.get(id=version.captured_image_id)
    DeletionRepository.request(_target(organization, "captured_image", line.id), user)
    with pytest.raises(ConflictError, match="already reserved"):
        DeletionRepository.request(_target(organization, "image", version.id), user)


def test_cancelling_restores_every_reserved_state(organization, user, version):
    line = CapturedImage.objects.get(id=version.captured_image_id)
    view = DeletionRepository.request(
        _target(organization, "captured_image", line.id), user
    )
    assert CapturedImage.objects.get(id=line.id).status == "pending_deletion"
    cancelled = DeletionRepository.cancel(organization.id, view["id"])
    assert (cancelled["phase"], cancelled["can_cancel"]) == ("cancelled", False)
    assert CapturedImage.objects.get(id=line.id).status == "active"
    assert ImageInstance.objects.get(id=version.id).status == "ready"
    assert (
        DeletionRepository.cancel(organization.id, view["id"])["phase"] == "cancelled"
    )


def test_no_undo_once_physical_deletion_began(organization, user, runner, version):
    view = DeletionRepository.request(_target(organization, "image", version.id), user)
    task = Task.objects.create(runner=runner, type="delete_image")
    ImageDeletionRequest.objects.filter(id=view["id"]).update(
        children={f"image:{version.id}": str(task.id)}
    )
    with pytest.raises(ConflictError, match="no undo"):
        DeletionRepository.cancel(organization.id, view["id"])
    assert not can_cancel(ImageDeletionRequest.objects.get(id=view["id"]))


def test_a_failed_request_reopens_only_its_failed_children(
    organization, user, runner, version
):
    view = DeletionRepository.request(_target(organization, "image", version.id), user)
    failed = Task.objects.create(runner=runner, type="delete_image", status="failed")
    ImageDeletionRequest.objects.filter(id=view["id"]).update(
        phase="failed", children={f"image:{version.id}": str(failed.id)}
    )
    ImageInstance.objects.filter(id=version.id).update(status="delete_failed")
    retried = DeletionRepository.request(
        _target(organization, "image", version.id), user
    )
    plan = ImageDeletionRequest.objects.get(id=view["id"])
    assert (retried["id"], plan.phase, plan.children) == (
        view["id"],
        "waiting_inventory",
        {},
    )
    assert plan.approval.get("failed_children") == [str(failed.id)]
    assert ImageInstance.objects.get(id=version.id).status == "pending_deletion"


def test_requests_are_listed_per_organization_newest_first(
    organization, user, runner, version
):
    _, (other,) = make_line(runner, user)
    first = DeletionRepository.request(_target(organization, "image", version.id), user)
    second = DeletionRepository.request(_target(organization, "image", other.id), user)
    assert [view["id"] for view in DeletionRepository.list(organization.id)] == [
        second["id"],
        first["id"],
    ]
    assert [
        view["id"]
        for view in DeletionRepository.list(organization.id, uuid.UUID(first["id"]))
    ] == [first["id"]]

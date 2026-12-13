"""Captures publish image versions: a new line starts at v1, numbers only grow."""

import pytest

from apps.runners.models.images import (
    CapturedImage,
    ImageInstance,
)
from apps.runners.models.runners import Runner
from apps.runners.repositories.image_generations import ImageGenerationRepository
from apps.runners.services.capture import CaptureService
from common.exceptions import ConflictError, NotFoundError
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    create_image,
    create_user,
    make_line,
    qemu_workspace,
)
from tests.apps.runners.support.workflows import has_busy_agent, required

pytestmark = pytest.mark.django_db


def test_new_image_capture_creates_line_with_v1(runner, user):
    ws = qemu_workspace(
        runner, user, create_image(runner, user), status=WorkspaceStatus.STOPPED
    )
    CaptureService.allocate(
        ws.id, "  My image ", message=" first ", has_busy_agent=has_busy_agent
    )
    image = ImageInstance.objects.get(origin_workspace=ws)
    assert required(image.captured_image).name == "My image"
    assert image.generation == 1
    assert image.message == "first"
    assert image.min_disk_size_gb == 20
    assert image.status == "capturing"


def test_new_version_numbers_are_monotonic_and_never_reused(runner, user):
    line, (v1, _failed) = make_line(runner, user, ("ready", "failed"))
    ws = qemu_workspace(runner, user, v1, status=WorkspaceStatus.STOPPED)
    CaptureService.allocate(
        ws.id, captured_image_id=line.id, message="next", has_busy_agent=has_busy_agent
    )
    image = ImageInstance.objects.get(origin_workspace=ws)
    assert image.captured_image_id == line.id
    assert image.generation == 3


def test_new_version_preconditions(runner, user, organization):
    other = create_user("other")
    foreign_line, _ = make_line(runner, other)
    other_runner = Runner.objects.create(
        name="other", api_token_hash="h2", organization=organization
    )
    remote_line, _ = make_line(other_runner, user)
    line, (v1,) = make_line(runner, user)
    ws = qemu_workspace(runner, user, v1, status=WorkspaceStatus.STOPPED)
    with pytest.raises(ConflictError, match="name is required"):
        CaptureService.allocate(ws.id, " ", has_busy_agent=has_busy_agent)
    with pytest.raises(NotFoundError):
        CaptureService.allocate(
            ws.id, captured_image_id=foreign_line.id, has_busy_agent=has_busy_agent
        )
    with pytest.raises(ConflictError, match="runner"):
        CaptureService.allocate(
            ws.id, captured_image_id=remote_line.id, has_busy_agent=has_busy_agent
        )
    CapturedImage.objects.filter(pk=line.id).update(status="pending_deletion")
    with pytest.raises(ConflictError, match="being deleted"):
        CaptureService.allocate(
            ws.id, captured_image_id=line.id, has_busy_agent=has_busy_agent
        )
    CapturedImage.objects.filter(pk=line.id).update(status="active")
    ImageInstance.objects.create(
        runner=runner,
        captured_image=line,
        generation=2,
        name="Image",
        status="capturing",
    )
    with pytest.raises(ConflictError, match="being captured"):
        CaptureService.allocate(
            ws.id, captured_image_id=line.id, has_busy_agent=has_busy_agent
        )
    assert not CapturedImage.objects.filter(name="").exists()


def test_new_workspaces_only_use_the_latest_version(runner, user):
    _, (v1, v2) = make_line(runner, user, ("ready", "ready"))
    with pytest.raises(ConflictError, match="latest"):
        ImageGenerationRepository.validate_selection(v1.id)
    assert ImageGenerationRepository.validate_selection(v2.id).id == v2.id
    v2.status = "pending_deletion"
    v2.save(update_fields=["status"])
    assert ImageGenerationRepository.validate_selection(v1.id).id == v1.id

"""Image lines: selected versions, pins, reservations and retention inputs."""

from __future__ import annotations

import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.runners.models.images import (
    CapturedImage,
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.repositories.image_lines import (
    ImageLine,
    ImageLineRepository,
    RetentionRepository,
)
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    create_built_image,
    create_workspace,
    make_line,
)

pytestmark = pytest.mark.django_db

lines = ImageLineRepository


def _line(captured: CapturedImage) -> ImageLine:
    return ImageLine("captured", captured.id, captured.name, captured.runner_id)


def test_versions_know_their_line(runner, user):
    captured, (version,) = make_line(runner, user, name="Mine")
    built = create_built_image(runner, user)
    assert built.build_job is not None
    found = lines.lines_for_images([version, built])
    assert found[version.id] == _line(captured)
    assert found[built.id] == ImageLine(
        "definition",
        built.build_job.id,
        built.build_job.image_definition.name,
        runner.id,
    )
    assert lines.captured(captured.id) == _line(captured)
    assert lines.captured(uuid.uuid4()) is None


def test_line_reads_leave_the_build_log_in_the_database(runner, user):
    built = create_built_image(runner, user)
    ImageBuildJob.objects.update(build_log="x" * 1000)
    fresh = ImageInstance.objects.get(id=built.id)
    with CaptureQueriesContext(connection) as queries:
        line = lines.lines_for_images([fresh])[fresh.id]
        assert lines.latest_many([line]) == {line: built}
        (row,) = lines.version_rows_for_lines([line])
        assert row.build_job is not None
        assert row.build_job.image_definition.name == line.name
    assert not [query for query in queries if "build_log" in query["sql"]]


def test_the_latest_captured_version_is_the_newest_usable_ready_one(runner, user):
    captured, versions = make_line(runner, user, ("ready", "ready", "failed"))
    line = _line(captured)
    assert lines.latest(line) == versions[1]
    assert lines.latest_for(versions[0]) == versions[1]
    ImageInstance.objects.filter(id=versions[1].id).update(runner_ref="")
    assert lines.latest(line) == versions[0]
    CapturedImage.objects.filter(id=captured.id).update(status="pending_deletion")
    assert lines.latest(line) is None
    assert lines.latest(None) is None


def test_a_build_offers_its_current_generation_while_everything_is_active(runner, user):
    built = create_built_image(runner, user)
    job = ImageBuildJob.objects.get(id=built.build_job_id)
    line = lines.line_of(built)
    assert lines.latest(line) == built
    ImageDefinition.objects.filter(id=job.image_definition_id).update(
        status="deactivated"
    )
    assert lines.latest(line) is None
    ImageDefinition.objects.filter(id=job.image_definition_id).update(status="active")
    job.status = "deactivated"
    job.save(update_fields=["status"])
    assert lines.latest(line) is None


def test_many_lines_resolve_together(runner, user):
    first, (one,) = make_line(runner, user)
    second, _ = make_line(runner, user, ("failed",))
    built = create_built_image(runner, user)
    selected = lines.latest_many([_line(first), _line(second), lines.line_of(built)])
    assert list(selected.values()) == [one, None, built]


def test_pins_count_base_and_pending_workspaces_except_deleted(runner, user):
    _, (old, new) = make_line(runner, user, ("ready", "ready"))
    on_old = create_workspace(runner=runner, created_by=user, base_image_instance=old)
    moving = create_workspace(
        runner=runner,
        created_by=user,
        base_image_instance=old,
        pending_base_image_instance=new,
    )
    create_workspace(
        runner=runner,
        created_by=user,
        base_image_instance=new,
        status=WorkspaceStatus.DELETED,
    )
    assert set(lines.pinning_workspaces([new.id])) == {moving}
    assert set(lines.pinning_workspaces([old.id])) == {on_old, moving}
    assert lines.pin_counts([old.id, new.id]) == {old.id: 2, new.id: 1}


def test_ready_versions_newest_first_grouped_by_line(runner, user):
    captured, versions = make_line(runner, user, ("ready", "failed", "ready", "ready"))
    built = create_built_image(runner, user)
    line = _line(captured)
    assert lines.ready_ids(line, 2) == [versions[3].id, versions[2].id]
    grouped = lines.ready_ids_many([line, lines.line_of(built)])
    assert grouped == {
        ("captured", captured.id): [versions[3].id, versions[2].id, versions[0].id],
        ("definition", built.build_job_id): [built.id],
    }
    assert set(lines.ready_versions_excluding(line, {versions[3].id})) == {
        versions[0],
        versions[2],
    }


def test_live_deletions_reserve_their_images(organization, user):
    target = uuid.uuid4()
    image = uuid.uuid4()
    request = ImageDeletionRequest.objects.create(
        organization=organization,
        requested_by=user,
        target_type="captured_image",
        target_id=target,
        previous={f"image:{image}": "ready", "workspace:x": "running"},
    )
    assert lines.reserved_image_ids() == {str(image)}
    assert lines.reserved_image_ids(("captured_image", target)) == set()
    assert lines.reserved_image_ids(("captured_image", uuid.uuid4())) == {str(image)}
    request.phase = "completed"
    request.save(update_fields=["phase"])
    assert lines.reserved_image_ids() == set()


def test_users_see_their_own_live_captured_lines(runner, user, organization):
    mine, _ = make_line(runner, user, name="Mine")
    gone, _ = make_line(runner, user, name="Gone")
    CapturedImage.objects.filter(id=gone.id).update(status="deleted")
    assert list(lines.captured_lines(organization.id, user.id)) == [mine]
    assert lines.captured_line(mine.id, organization.id) == mine
    assert lines.captured_line(mine.id, uuid.uuid4()) is None
    lines.rename_captured(mine.id, "Renamed")
    assert CapturedImage.objects.get(id=mine.id).name == "Renamed"


def test_version_rows_hide_deleted_versions(runner, user):
    captured, versions = make_line(runner, user, ("ready", "deleted", "ready"))
    rows = lines.version_rows(_line(captured))
    assert [row.id for row in rows] == [versions[2].id, versions[0].id]


def test_a_line_is_finalized_once_its_last_version_is_deleted(runner, user):
    captured, (version,) = make_line(runner, user)
    assert not lines.finalize_captured(captured.id)
    ImageInstance.objects.filter(id=version.id).update(status="deleted")
    assert lines.finalize_captured(captured.id)
    assert not lines.finalize_captured(captured.id)
    assert CapturedImage.objects.get(id=captured.id).status == "deleted"


def test_version_numbers_are_never_reused(runner, user):
    captured, _ = make_line(runner, user, ("ready", "failed"))
    assert lines.next_captured_version(captured.id) == 3
    assert lines.next_captured_version(uuid.uuid4()) == 1


def test_retention_sees_live_lines_and_their_settings(runner, user, organization):
    active, (version,) = make_line(runner, user)
    pending, _ = make_line(runner, user, name="Pending")
    CapturedImage.objects.filter(id=pending.id).update(status="pending_deletion")
    built = create_built_image(runner, user)
    retired_job = ImageBuildJob.objects.create(
        runner=runner,
        image_definition=ImageDefinition.objects.create(name="Old"),
        status="deleted",
    )
    found = dict(RetentionRepository.lines())
    assert _line(active) in found
    assert lines.line_of(built) in found
    assert all(line.id not in {pending.id, retired_job.id} for line in found)
    assert set(found.values()) == {organization.id}
    organization.image_versions_to_keep = 4
    organization.save(update_fields=["image_versions_to_keep"])
    assert RetentionRepository.configured_keep(organization.id) == 4
    assert RetentionRepository.configured_keep(uuid.uuid4()) is None
    assert [line.id for line in RetentionRepository.pending_lines()] == [pending.id]
    assert set(RetentionRepository.finalizable_line_ids()) == {active.id, pending.id}
    with RetentionRepository.lock_line(runner.id):
        assert RetentionRepository.recoverable_versions(active.id) == [version]


def test_recoverable_versions_skip_settling_states(runner, user):
    captured, _ = make_line(
        runner, user, ("ready", "deleted", "deleting", "capturing", "failed")
    )
    assert {
        v.status for v in RetentionRepository.recoverable_versions(captured.id)
    } == {
        "ready",
        "failed",
    }


def test_only_live_line_deletions_count(organization, user, runner):
    captured, _ = make_line(runner, user)
    request = ImageDeletionRequest.objects.create(
        organization=organization,
        requested_by=user,
        target_type="captured_image",
        target_id=captured.id,
    )
    assert RetentionRepository.has_line_deletion(captured.id)
    request.phase = "cancelled"
    request.save(update_fields=["phase"])
    assert not RetentionRepository.has_line_deletion(captured.id)

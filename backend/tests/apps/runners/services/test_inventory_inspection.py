"""Characterize the cached storage read model independently of scan intake."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
    ImageInstance,
)
from apps.runners.models.inventory import (
    InventoryRuntime,
    InventorySnapshot,
)
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.disposition import ActivityRecords, ActivityRepository
from apps.runners.repositories.inventory import InventoryRepository
from apps.runners.schemas.runners import StorageRuntimeOut
from apps.runners.services.inventory_inspection import (
    InventoryInspectionService,
    StorageInspection,
)
from tests.apps.runners.factories import build_version_fields, capture_version_fields
from tests.apps.runners.support.workflows import scan

pytestmark = pytest.mark.django_db


def test_inspection_without_observations_preserves_empty_contract(runner) -> None:
    """Even an unscanned runner has one unknown runtime and all workflow lists."""
    assert InventoryInspectionService.inspect(runner) == StorageInspection(
        runner_id=str(runner.id),
        runner_online=True,
        latest_snapshot_id=None,
        latest_complete=False,
        runtimes=[
            StorageRuntimeOut(
                fresh=False,
                snapshot_id=None,
                epoch=None,
                sequence=None,
                collected_at=None,
                received_at=None,
                filesystems=[],
                resources=[],
                diagnostics=None,
            )
        ],
        generations=[],
        workspace_owners={},
        activity=ActivityRecords(
            operations=[], capture_requests=[], recreate_requests=[], deletions=[]
        ),
    )


@pytest.mark.parametrize(
    ("age_seconds", "expected"), [(299, True), (300, False), (-1, False)]
)
def test_inspection_freshness_uses_both_clocks(
    runner, monkeypatch, age_seconds: int, expected: bool
) -> None:
    """Old or future collected timestamps never count as current evidence."""
    assert InventoryRepository.record(str(runner.id), runner.sid, scan())
    now = timezone.now()
    InventorySnapshot.objects.update(received_at=now)
    InventoryRuntime.objects.update(collected_at=now - timedelta(seconds=age_seconds))
    monkeypatch.setattr(timezone, "now", lambda: now)

    detail = InventoryInspectionService.inspect(runner)
    assert detail.runtimes[0].fresh is expected


def test_inspection_never_reconciles_or_writes(runner, workspace) -> None:
    """Reading the cached graph issues only SELECTs and never repairs pins."""
    assert InventoryRepository.record(
        str(runner.id),
        runner.sid,
        scan(
            resources=[
                {
                    "resource_id": "domain",
                    "kind": "workspace",
                    "managed": True,
                    "metadata": {"workspace_id": str(workspace.id)},
                }
            ]
        ),
    )
    with CaptureQueriesContext(connection) as queries:
        detail = InventoryInspectionService.inspect(runner)

    assert queries.captured_queries
    assert all(query["sql"].startswith("SELECT") for query in queries)
    [generation] = detail.generations
    assert generation.dependencies[0].id == str(workspace.id)
    assert Workspace.objects.get(pk=workspace.pk).base_image_instance_id == (
        workspace.base_image_instance_id
    )


def test_repository_inputs_project_without_lazy_orm_queries(
    runner, workspace, user, monkeypatch, django_assert_num_queries
) -> None:
    """Once repository ports return, even related display fields are in memory."""
    from apps.runners.repositories.image_lines import (
        ImageLineRepository,
        RetentionRepository,
    )
    from apps.runners.services.image_retention import ImageRetentionService

    definition = ImageDefinition.objects.create(
        name="Build line", organization=runner.organization
    )
    job = ImageBuildJob.objects.create(runner=runner, image_definition=definition)
    built = ImageInstance.objects.create(
        runner=runner,
        name="Built",
        created_by=user,
        **build_version_fields(runner, build_job=job),
        runner_ref="base",
    )
    captured = ImageInstance.objects.create(
        runner=runner,
        name="Captured",
        created_by=user,
        runner_ref="captured",
        **capture_version_fields(runner, user, "Captured line"),
    )
    workspace.base_image_instance = built
    workspace.pending_base_image_instance = captured
    workspace.save()
    assert InventoryRepository.record(
        str(runner.id),
        runner.sid,
        scan(
            resources=[
                {"resource_id": "base", "kind": "image", "managed": True},
                {
                    "resource_id": "disk",
                    "kind": "disk",
                    "managed": True,
                    "allocated_bytes": 123,
                    "aliases": ["disk-alias"],
                    "dependencies": ["base"],
                    "metadata": {"workspace_id": str(workspace.id)},
                },
            ]
        ),
    )
    data = InventoryRepository.load_inspection(runner)
    monkeypatch.setattr(InventoryRepository, "load_inspection", lambda _: data)
    monkeypatch.setattr(ImageRetentionService, "keep_for", lambda _: 1)
    monkeypatch.setattr(ImageLineRepository, "latest", lambda _: None)
    monkeypatch.setattr(RetentionRepository, "owner_of", lambda _: None)
    monkeypatch.setattr(ImageRetentionService, "retention_labels", lambda *_: {})
    monkeypatch.setattr(
        ActivityRepository,
        "records",
        lambda _: ActivityRecords(
            operations=[], capture_requests=[], recreate_requests=[], deletions=[]
        ),
    )

    with django_assert_num_queries(0):
        detail = InventoryInspectionService.inspect(runner)

    images = {row.id: row for row in detail.generations}
    assert images[str(built.id)].definition_name == "Build line"
    assert images[str(captured.id)].line_name == "Captured line"
    for image in (images[str(built.id)], images[str(captured.id)]):
        assert image.dependencies[0].id == str(workspace.id)
        assert image.dependencies[0].allocated_bytes == 123

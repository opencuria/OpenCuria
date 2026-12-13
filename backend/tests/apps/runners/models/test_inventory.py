"""Inventory rows: one scan per snapshot, unique identities and evidence that outlives rows."""

from __future__ import annotations

import uuid

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.runners.models.inventory import (
    InventoryAlias,
    InventoryEdge,
    InventoryRefresh,
    InventoryResource,
    InventoryRuntime,
    InventorySnapshot,
)

pytestmark = pytest.mark.django_db


def _snapshot(runner, sequence: int = 1, epoch: uuid.UUID | None = None):
    return InventorySnapshot.objects.create(
        runner=runner, session="sid", epoch=epoch or uuid.uuid4(), sequence=sequence
    )


def _resource(runner, physical_id: str = "/disk", **fields: object):
    runtime = InventoryRuntime.objects.create(
        snapshot=_snapshot(runner), collected_at=timezone.now()
    )
    return InventoryResource.objects.create(
        runtime=runtime, physical_id=physical_id, kind="disk", **fields
    )


def test_a_sequence_is_recorded_once_per_runner_session_and_epoch(runner):
    epoch = uuid.uuid4()
    first = _snapshot(runner, 1, epoch)
    assert not first.complete
    assert str(first) == f"InventorySnapshot({runner.id}, seq=1)"
    _snapshot(runner, 1)  # a new epoch starts its own sequence
    with transaction.atomic(), pytest.raises(IntegrityError):
        _snapshot(runner, 1, epoch)


def test_a_snapshot_holds_one_runtime_scan(runner):
    snapshot = _snapshot(runner)
    runtime = InventoryRuntime.objects.create(
        snapshot=snapshot, collected_at=timezone.now()
    )
    assert (runtime.errors, runtime.filesystems, runtime.foreign_resource_count) == (
        [],
        [],
        0,
    )
    assert str(runtime) == f"InventoryRuntime(snapshot={snapshot.id})"
    with transaction.atomic(), pytest.raises(IntegrityError):
        InventoryRuntime.objects.create(snapshot=snapshot, collected_at=timezone.now())


def test_resources_aliases_and_edges_are_unique_in_their_scan(runner):
    resource = _resource(runner)
    assert (resource.managed, resource.state, resource.metadata) == (
        False,
        "unknown",
        {},
    )
    assert str(resource) == "InventoryResource(disk, /disk)"
    base = InventoryResource.objects.create(
        runtime=resource.runtime, physical_id="/base", kind="image"
    )
    alias = InventoryAlias.objects.create(resource=resource, reference="ref")
    edge = InventoryEdge.objects.create(source=resource, target=base)
    assert str(alias) == f"InventoryAlias({resource.id}, ref)"
    assert str(edge) == f"InventoryEdge({resource.id} -> {base.id})"
    for duplicate in (
        lambda: InventoryResource.objects.create(
            runtime=resource.runtime, physical_id="/disk", kind="disk"
        ),
        lambda: InventoryAlias.objects.create(resource=resource, reference="ref"),
        lambda: InventoryEdge.objects.create(source=resource, target=base),
    ):
        with transaction.atomic(), pytest.raises(IntegrityError):
            duplicate()


def test_physical_evidence_outlives_the_rows_it_was_matched_to(runner, workspace):
    resource = _resource(
        runner, image=workspace.base_image_instance, workspace=workspace
    )
    image = workspace.base_image_instance
    workspace.delete()
    resource.refresh_from_db()
    assert (resource.image_id, resource.workspace_id) == (image.id, None)
    image.delete()
    resource.refresh_from_db()
    assert resource.image_id is None


def test_a_scan_goes_with_its_snapshot_and_its_runner(runner):
    resource = _resource(runner)
    InventoryAlias.objects.create(resource=resource, reference="ref")
    refresh = InventoryRefresh.objects.create(runner=runner)
    assert str(refresh) == f"InventoryRefresh({runner.id})"
    runner.delete()
    assert not InventorySnapshot.objects.exists()
    assert not InventoryResource.objects.exists()
    assert not InventoryAlias.objects.exists()
    assert not InventoryRefresh.objects.exists()

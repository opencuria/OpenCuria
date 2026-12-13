"""Deletion graphs: same-organization targets, proven inventory and structural digests."""

from __future__ import annotations

import uuid

import pytest

from apps.runners.domain.deletion import DeletionGraph, DeletionTarget
from apps.runners.enums import RunnerStatus
from apps.runners.models.images import ImageBuildJob, ImageDefinition, ImageInstance
from apps.runners.models.runners import Runner
from apps.runners.repositories.deletion_graph import DeletionGraphRepository
from common.exceptions import ConflictError, NotFoundError
from tests.apps.runners.factories import (
    create_built_image,
    create_org,
    create_workspace,
    make_line,
)
from tests.apps.runners.support.workflows import observe, published_image, resource

pytestmark = pytest.mark.django_db

graphs = DeletionGraphRepository


def _image(organization, image_id) -> DeletionTarget:
    return DeletionTarget(organization.id, "image", image_id)


def test_targets_resolve_only_inside_their_organization(organization, runner, user):
    _, (version,) = make_line(runner, user)
    scope = graphs.resolve(_image(organization, version.id))
    assert ([image.id for image in scope.images], scope.runner_ids) == (
        [version.id],
        {runner.id},
    )
    with pytest.raises(NotFoundError, match="Deletion target"):
        graphs.resolve(_image(create_org(), version.id))
    with pytest.raises(ConflictError, match="Unknown deletion target type"):
        graphs.resolve(DeletionTarget(organization.id, "workspace", version.id))


def test_global_recipes_are_never_deletion_targets(organization, runner, user):
    built = create_built_image(runner, user)
    job = ImageBuildJob.objects.get(id=built.build_job_id)
    standard = ImageDefinition.objects.create(name="Std")
    with pytest.raises(NotFoundError):
        graphs.resolve(DeletionTarget(organization.id, "definition", standard.id))
    own = graphs.resolve(
        DeletionTarget(organization.id, "definition", job.image_definition_id)
    )
    assert ([j.id for j in own.jobs], [i.id for i in own.images]) == (
        [job.id],
        [built.id],
    )
    assignment = graphs.resolve(DeletionTarget(organization.id, "assignment", job.id))
    assert [j.id for j in assignment.jobs] == [job.id]


def test_deleted_versions_are_not_roots(organization, runner, user):
    line, versions = make_line(runner, user, ("ready", "deleted"))
    scope = graphs.resolve(DeletionTarget(organization.id, "captured_image", line.id))
    assert [image.id for image in scope.images] == [versions[0].id]


def test_an_offline_runner_or_missing_inventory_blocks_the_graph(
    organization, runner, user
):
    _, (version,) = make_line(runner, user)
    assert graphs.graph(_image(organization, version.id))["blockers"] == ["inventory"]
    Runner.objects.filter(id=runner.id).update(status=RunnerStatus.OFFLINE)
    graph = graphs.graph(_image(organization, version.id))
    assert (graph["blockers"], graph["snapshots"]) == (["offline"], [])


def test_a_proven_scan_lists_the_cascade_and_its_pins(organization, runner, user):
    root = published_image(runner, user)
    workspace = create_workspace(
        runner=runner, created_by=user, base_image_instance=root
    )
    observe(runner, [resource(root), resource(workspace, [root.runner_ref])])
    graph = graphs.graph(_image(organization, root.id))
    assert graph["blockers"] == []
    assert graph["roots"] == [str(root.id)]
    assert [entity["id"] for entity in graph["workspaces"]] == [str(workspace.id)]
    assert graph["pins"] == [[str(workspace.id), str(root.id)]]
    assert graph["counts"] == {"images": 1, "workspaces": 1}
    assert len(graph["edges"]) == 1
    assert graph["snapshots"][0]["runner_id"] == str(runner.id)


def test_unobserved_roots_and_pinning_workspaces_block(organization, runner, user):
    root = published_image(runner, user)
    workspace = create_workspace(
        runner=runner, created_by=user, base_image_instance=root
    )
    observe(runner, [])
    blockers = graphs.graph(_image(organization, root.id))["blockers"]
    assert set(blockers) == {
        f"missing_image:{root.id}",
        f"missing_workspace:{workspace.id}",
    }


def test_a_failed_placeholder_needs_no_inventory_entry(organization, runner, user):
    _, (failed,) = make_line(runner, user, ("failed",))
    observe(runner, [])
    assert graphs.graph(_image(organization, failed.id))["blockers"] == []


def test_unmanaged_or_unknown_dependencies_block(organization, runner, user):
    root = published_image(runner, user)
    entry = resource(root, ["/foreign/disk"])
    observe(
        runner,
        [entry, {"resource_id": "/foreign/disk", "kind": "disk", "managed": False}],
    )
    blockers = graphs.graph(_image(organization, root.id))["blockers"]
    assert "unknown_dependency:/foreign/disk" in blockers


def test_names_and_labels_do_not_change_the_digest(organization, runner, user):
    root = published_image(runner, user)
    observe(runner, [resource(root)])
    before = graphs.graph(_image(organization, root.id))["fingerprint"]
    ImageInstance.objects.filter(id=root.id).update(name="Renamed")
    assert graphs.graph(_image(organization, root.id))["fingerprint"] == before
    observe(runner, [{**resource(root), "state": "unknown"}])
    unknown = graphs.graph(_image(organization, root.id))
    assert (
        unknown["resources"] == graphs.graph(_image(organization, root.id))["resources"]
    )
    assert unknown["fingerprint"] != before
    observe(runner, [])
    assert graphs.graph(_image(organization, root.id))["fingerprint"] != before


def _complete(resources: list[str], edges: list[list[str]]) -> DeletionGraph:
    return {
        "roots": [],
        "images": [],
        "workspaces": [],
        "resources": [
            {
                "key": key,
                "image_id": None,
                "workspace_id": None,
                "kind": "disk",
                "managed": True,
                "aliases": [],
            }
            for key in resources
        ],
        "edges": edges,
        "pins": [],
        "blockers": [],
        "snapshots": [{"runner_id": str(uuid.uuid4()), "snapshot_id": 1}],
        "counts": {"images": 0, "workspaces": 0},
        "fingerprint": "",
    }


def test_only_a_complete_physical_graph_can_prove_a_cycle():
    cycle = _complete(["a", "b"], [["a", "b"], ["b", "a"]])
    assert graphs.has_physical_dependency_cycle(cycle)
    assert not graphs.has_physical_dependency_cycle(
        _complete(["a", "b", "c"], [["a", "b"], ["b", "c"], ["a", "c"]])
    )
    assert not graphs.has_physical_dependency_cycle(
        _complete(["a", "b"], [["a", "b"], ["b", "a"], ["a", "outside"]])
    )
    assert not graphs.has_physical_dependency_cycle({**cycle, "blockers": ["offline"]})
    assert not graphs.has_physical_dependency_cycle({**cycle, "snapshots": []})

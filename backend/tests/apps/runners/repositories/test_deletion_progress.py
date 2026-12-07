"""Deletion progress: one evidence-gated step at a time, delivery rechecked."""

from __future__ import annotations

import pytest

from apps.runners.enums import RunnerStatus
from apps.runners.models.images import ImageDeletionRequest, ImageInstance
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Task
from apps.runners.repositories import deletion_progress
from apps.runners.repositories.deletion_progress import DeletionProgressRepository
from tests.apps.runners.factories import create_workspace
from tests.apps.runners.support.workflows import (
    observe,
    published_image,
    request_deletion,
    resource,
)

pytestmark = pytest.mark.django_db

progress = DeletionProgressRepository


def _plan(view) -> ImageDeletionRequest:
    return ImageDeletionRequest.objects.get(id=view["id"])


def test_without_fresh_inventory_the_request_waits(runner, user):
    root = published_image(runner, user)
    view = request_deletion(runner, user, root)
    progress.advance(_plan(view).id)
    plan = _plan(view)
    assert (plan.phase, plan.diagnostic) == ("waiting_inventory", "inventory")
    assert plan.children == {}
    Runner.objects.filter(id=runner.id).update(status=RunnerStatus.OFFLINE)
    progress.advance(plan.id)
    assert _plan(view).phase == "waiting_offline"


def test_a_proven_unused_root_releases_one_deletion_child(runner, user):
    root = published_image(runner, user)
    observe(runner, [resource(root)])
    view = request_deletion(runner, user, root)
    progress.advance(_plan(view).id)
    plan = _plan(view)
    (child_id,) = plan.children.values()
    assert plan.children == {f"image:{root.id}": child_id}
    assert Task.objects.get(id=child_id).type == "delete_image"
    assert ImageInstance.objects.get(id=root.id).deleting_task_id is not None
    assert progress.delivery_allowed(child_id)


def test_a_deferred_root_waits_for_its_dependents(runner, user):
    root = published_image(runner, user)
    workspace = create_workspace(
        runner=runner, created_by=user, base_image_instance=root
    )
    observe(runner, [resource(root), resource(workspace, [root.runner_ref])])
    view = request_deletion(runner, user, root)
    progress.advance(_plan(view).id)
    plan = _plan(view)
    assert (plan.phase, plan.children) == ("waiting_dependency", {})


def test_a_forced_request_removes_workspaces_before_their_image(runner, user):
    root = published_image(runner, user)
    workspace = create_workspace(
        runner=runner, created_by=user, base_image_instance=root
    )
    observe(runner, [resource(root), resource(workspace, [root.runner_ref])])
    view = request_deletion(runner, user, root, force=True)
    progress.advance(_plan(view).id)
    assert list(_plan(view).children) == [f"workspace:{workspace.id}"]


def test_a_changed_graph_withholds_forced_delivery(runner, user):
    root = published_image(runner, user)
    observe(runner, [resource(root)])
    view = request_deletion(runner, user, root, force=True)
    progress.advance(_plan(view).id)
    (child_id,) = _plan(view).children.values()
    workspace = create_workspace(
        runner=runner, created_by=user, base_image_instance=root
    )
    assert not progress.delivery_allowed(child_id)  # unobserved pin: blocked
    assert _plan(view).phase == "executing"
    observe(runner, [resource(root), resource(workspace, [root.runner_ref])])
    assert not progress.delivery_allowed(child_id)
    plan = _plan(view)
    assert (plan.phase, plan.diagnostic) == (
        "reconfirmation_required",
        "Graph changed before delivery; command withheld",
    )


def test_commands_of_other_workflows_are_delivered(runner, workspace):
    task = Task.objects.create(
        runner=runner, workspace=workspace, type="stop_workspace"
    )
    assert progress.delivery_allowed(task.id)


def test_finished_requests_take_no_step(runner, user):
    root = published_image(runner, user)
    view = request_deletion(runner, user, root)
    ImageDeletionRequest.objects.filter(id=view["id"]).update(phase="cancelled")
    progress.advance(_plan(view).id)
    assert _plan(view).phase == "cancelled"


def test_one_broken_request_does_not_stall_the_others(runner, user, monkeypatch):
    first = request_deletion(runner, user, published_image(runner, user, "a"))
    second = request_deletion(runner, user, published_image(runner, user, "b"))
    advanced: list[str] = []
    real = progress.advance

    def advance(identity):
        advanced.append(str(identity))
        if str(identity) == first["id"]:
            raise RuntimeError("corrupt approval")
        real(identity)

    monkeypatch.setattr(DeletionProgressRepository, "advance", staticmethod(advance))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(deletion_progress.log, "exception", lambda *a, **k: None)
        progress.tick()
    assert set(advanced) == {first["id"], second["id"]}
    assert _plan(second).phase == "waiting_inventory"


def test_a_deferred_child_is_withheld_once_a_dependent_appears(runner, user):
    root = published_image(runner, user)
    observe(runner, [resource(root)])
    view = request_deletion(runner, user, root)
    progress.advance(_plan(view).id)
    (child_id,) = _plan(view).children.values()
    workspace = create_workspace(
        runner=runner, created_by=user, base_image_instance=root
    )
    observe(runner, [resource(root), resource(workspace, [root.runner_ref])])
    assert not progress.delivery_allowed(child_id)

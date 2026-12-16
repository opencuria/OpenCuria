"""Instance runners in persistence: who they serve and handing them over."""

from __future__ import annotations

import pytest

from apps.runners.models.images import ImageBuildJob, ImageDefinition
from apps.runners.repositories.deletion import DeletionRepository
from apps.runners.repositories.runners import RunnerRepository
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    create_built_image,
    create_image,
    create_member,
    create_org,
    create_runner,
    create_workspace,
)
from tests.apps.runners.support.workflows import request_deletion

pytestmark = pytest.mark.django_db


def test_an_organization_is_served_by_its_own_and_the_instance_runners(
    runner, organization
):
    instance_runner = create_runner(instance=True)
    create_runner(create_org())

    assert set(RunnerRepository.list_serving(organization.id)) == {
        runner,
        instance_runner,
    }


def test_runners_move_between_an_organization_and_the_instance(
    runner, organization, user
):
    create_workspace(runner=runner, created_by=user)
    create_image(runner, user)

    shared = RunnerRepository.set_organization(runner.id, None)
    taken = RunnerRepository.set_organization(runner.id, organization)

    assert shared.organization_id is None
    assert taken.organization_id == organization.id


@pytest.mark.parametrize("held", ["workspace", "capture", "recipe_build"])
def test_what_others_hold_keeps_a_runner_with_the_instance(held, organization):
    instance_runner = create_runner(instance=True)
    other = create_org()
    member = create_member(other)
    if held == "workspace":
        create_workspace(
            runner=instance_runner,
            organization=other,
            created_by=member,
            base_image_instance=create_built_image(instance_runner),
        )
    elif held == "capture":
        create_image(instance_runner, member, organization=other)
    else:
        ImageBuildJob.objects.create(
            runner=instance_runner,
            image_definition=ImageDefinition.objects.create(
                name="Theirs", organization=other
            ),
        )

    with pytest.raises(ConflictError, match="Other organizations"):
        RunnerRepository.set_organization(instance_runner.id, organization)

    instance_runner.refresh_from_db()
    assert instance_runner.organization_id is None


def test_global_builds_and_deleted_rows_do_not_keep_a_runner(organization):
    instance_runner = create_runner(instance=True)
    other = create_org()
    create_workspace(
        runner=instance_runner,
        organization=other,
        created_by=create_member(other),
        status=WorkspaceStatus.DELETED,
        base_image_instance=create_built_image(instance_runner),
    )

    taken = RunnerRepository.set_organization(instance_runner.id, organization)

    assert taken.organization_id == organization.id


def test_image_deletions_in_progress_keep_a_runner_where_it_is(runner, user):
    image = create_image(runner, user)
    create_image(
        runner,
        user,
        captured_image=image.captured_image,
        generation=2,
        name="v2",
    )
    request_deletion(runner, user, image)

    with pytest.raises(ConflictError, match="image deletions"):
        RunnerRepository.set_organization(runner.id, None)

    runner.refresh_from_db()
    assert runner.organization_id is not None
    assert DeletionRepository.list_for_runner(runner.id)

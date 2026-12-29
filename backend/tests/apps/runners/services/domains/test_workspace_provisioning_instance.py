"""Workspaces on instance runners belong to the organization that creates them."""

from __future__ import annotations

import pytest

from apps.runners.models.images import ImageDefinition
from apps.runners.models.workspaces import Workspace
from apps.runners.services.domains.workspace_provisioning import WorkspaceRequest
from common.exceptions import NotFoundError
from tests.apps.runners.factories import (
    create_built_image,
    create_image,
    create_member,
    create_org,
    create_runner,
)

pytestmark = pytest.mark.django_db(transaction=True)


async def _create(service, organization, user, image_id, name="Shared host"):
    return await service.workspace_provisioning.create_workspace(
        WorkspaceRequest(image_instance_id=image_id, name=name),
        user=user,
        organization_id=organization.id,
    )


async def test_every_organization_creates_workspaces_from_instance_images(
    service, sio_mock, frontend
):
    instance_runner = create_runner(instance=True)
    image = create_built_image(instance_runner)
    first, second = create_org(), create_org()
    alice, bob = create_member(first), create_member(second)

    alices, _ = await _create(service, first, alice, image.id, "Alice")
    bobs, _ = await _create(service, second, bob, image.id, "Bob")

    assert (alices.runner_id, alices.organization_id) == (instance_runner.id, first.id)
    assert (bobs.runner_id, bobs.organization_id) == (instance_runner.id, second.id)
    assert sio_mock.emit.call_count == 2


async def test_clones_on_instance_runners_belong_to_the_cloning_organization(
    service, sio_mock, frontend
):
    instance_runner = create_runner(instance=True)
    organization = create_org()
    owner = create_member(organization)
    image = create_image(instance_runner, owner, organization=organization)

    (
        workspace,
        _,
    ) = await service.workspace_provisioning.create_workspace_from_image_instance(
        image.id, name="Clone", user=owner, organization_id=organization.id
    )

    assert workspace.organization_id == organization.id
    sio_mock.emit.assert_called_once()


@pytest.mark.parametrize("image", ["capture", "recipe"])
async def test_other_organizations_images_on_instance_runners_stay_hidden(
    service, sio_mock, image
):
    instance_runner = create_runner(instance=True)
    owner_org, other = create_org(), create_org()
    user = create_member(owner_org)
    create_member(other, user)
    if image == "capture":
        selected = create_image(instance_runner, user, organization=owner_org)
    else:
        recipe = ImageDefinition.objects.create(
            name="Private recipe", organization=owner_org
        )
        selected = create_built_image(instance_runner, user, definition=recipe)

    with pytest.raises(NotFoundError):
        await _create(service, other, user, selected.id)

    assert not await Workspace.objects.filter(name="Shared host").aexists()
    sio_mock.emit.assert_not_called()

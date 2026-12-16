"""Ownership filters: organizations own their rows, the instance its global builds."""

from __future__ import annotations

import pytest

from apps.runners.models.images import ImageBuildJob, ImageDefinition, ImageInstance
from apps.runners.models.runners import Runner
from apps.runners.repositories.tenancy import (
    owned_builds,
    owned_images,
    serving_runners,
    visible_builds,
)
from tests.apps.runners.factories import (
    create_built_image,
    create_image,
    create_org,
    create_runner,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def instance_runner() -> Runner:
    return create_runner(instance=True)


def test_runners_serve_their_organization_and_instance_runners_every_one(
    runner, organization, instance_runner
):
    create_runner(create_org())

    assert set(Runner.objects.filter(serving_runners(organization.id))) == {
        runner,
        instance_runner,
    }


def test_builds_belong_to_their_recipe_or_their_runner(
    runner, organization, instance_runner, user
):
    own_recipe = ImageDefinition.objects.create(name="Own", organization=organization)
    other_recipe = ImageDefinition.objects.create(
        name="Other", organization=create_org()
    )
    instance_global = create_built_image(instance_runner)
    org_global = create_built_image(runner)
    own_on_instance = create_built_image(instance_runner, definition=own_recipe)
    other_on_instance = create_built_image(instance_runner, definition=other_recipe)

    def builds(query) -> set[ImageInstance | None]:
        return {
            job.current_generation
            for job in ImageBuildJob.objects.filter(query).select_related(
                "current_generation"
            )
        }

    assert builds(owned_builds(organization.id)) == {org_global, own_on_instance}
    assert builds(owned_builds(None)) == {instance_global}
    assert builds(visible_builds(organization.id)) == {
        org_global,
        own_on_instance,
        instance_global,
    }
    assert other_on_instance not in builds(visible_builds(organization.id))


def test_images_belong_to_their_line(runner, organization, instance_runner, user):
    other = create_org()
    own_capture = create_image(instance_runner, user, organization=organization)
    create_image(instance_runner, user, organization=other)
    instance_build = create_built_image(instance_runner)
    org_build = create_built_image(runner)

    assert set(ImageInstance.objects.filter(owned_images(organization.id))) == {
        own_capture,
        org_build,
        *ImageInstance.objects.filter(captured_image__runner=runner),
    }
    assert set(ImageInstance.objects.filter(owned_images(None))) == {instance_build}
    for image in ImageInstance.objects.all():
        owner = image.owner_organization_id
        assert ImageInstance.objects.filter(owned_images(owner), pk=image.pk).exists()

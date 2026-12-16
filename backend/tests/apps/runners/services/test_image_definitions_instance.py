"""Recipe builds on instance runners: org recipes for org admins, global ones not."""

from __future__ import annotations

import pytest

from apps.organizations.models import MembershipRole
from apps.runners.exceptions import AdminRoleRequiredError, ImageRecipeNotFoundError
from apps.runners.models.images import ImageBuildJob, ImageDefinition
from apps.runners.services.image_definitions import BuildKey, ImageDefinitionService
from tests.apps.runners.factories import (
    create_member,
    create_org,
    create_runner,
    create_user,
)
from tests.apps.runners.services.test_image_definitions import _Builds

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def builds() -> _Builds:
    return _Builds()


@pytest.fixture
def recipes(builds) -> ImageDefinitionService:
    return ImageDefinitionService(builds)


@pytest.fixture
def admin(organization):
    return create_member(organization, role=MembershipRole.ADMIN)


@pytest.fixture
def instance_admin(organization):
    """A superuser who is a plain member of the organization."""
    return create_member(organization, create_user("root", is_superuser=True))


@pytest.fixture
def instance_runner():
    return create_runner(instance=True)


@pytest.fixture
def global_recipe() -> ImageDefinition:
    return ImageDefinition.objects.create(name="Global", base_distro="ubuntu:24.04")


@pytest.fixture
def own_recipe(organization) -> ImageDefinition:
    return ImageDefinition.objects.create(
        name="Own", base_distro="ubuntu:24.04", organization=organization
    )


async def test_org_admins_build_their_recipes_on_instance_runners(
    recipes, builds, admin, organization, instance_runner, own_recipe
):
    key = BuildKey(own_recipe.id, instance_runner.id)

    await recipes.create_build(admin, organization.id, key, message="m")
    await recipes.update_build(admin, organization.id, key, "deactivate")

    assert [name for name, _ in builds.calls] == ["trigger", "deactivate"]


async def test_only_instance_admins_build_global_recipes_on_instance_runners(
    recipes, builds, admin, instance_admin, organization, instance_runner, global_recipe
):
    key = BuildKey(global_recipe.id, instance_runner.id)

    with pytest.raises(AdminRoleRequiredError):
        await recipes.create_build(admin, organization.id, key)
    assert builds.calls == []
    await recipes.create_build(instance_admin, organization.id, key)
    with pytest.raises(AdminRoleRequiredError):
        await recipes.update_build(admin, organization.id, key, "rebuild")
    await recipes.update_build(instance_admin, organization.id, key, "rebuild")

    assert [name for name, _ in builds.calls] == ["trigger", "trigger"]


async def test_instance_admins_do_not_build_org_recipes_without_the_admin_role(
    recipes, instance_admin, organization, instance_runner, own_recipe
):
    with pytest.raises(AdminRoleRequiredError):
        await recipes.create_build(
            instance_admin, organization.id, BuildKey(own_recipe.id, instance_runner.id)
        )


def test_builds_on_instance_runners_are_listed_per_owner(
    recipes, admin, organization, instance_runner, global_recipe
):
    other = create_org()
    other_recipe = ImageDefinition.objects.create(name="Other", organization=other)
    shared = ImageBuildJob.objects.create(
        image_definition=global_recipe, runner=instance_runner
    )
    ImageBuildJob.objects.create(image_definition=other_recipe, runner=instance_runner)
    ImageBuildJob.objects.create(
        image_definition=global_recipe, runner=create_runner(other)
    )

    listed = recipes.list_builds(admin, organization.id, global_recipe.id)

    assert [build.id for build in listed] == [shared.id]
    with pytest.raises(ImageRecipeNotFoundError):
        recipes.list_builds(admin, organization.id, other_recipe.id)

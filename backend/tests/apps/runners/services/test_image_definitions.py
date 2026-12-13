"""Image recipe management: who may see or change recipes and their runner builds."""

from __future__ import annotations

import uuid

import pytest

from apps.accounts.models import User
from apps.organizations.models import MembershipRole
from apps.runners.exceptions import (
    AdminRoleRequiredError,
    ImageRecipeNotFoundError,
    ImageRecipeValidationError,
)
from apps.runners.models.images import ImageBuildJob, ImageDefinition
from apps.runners.models.runners import Runner
from apps.runners.schemas.images import ImageDefinitionCreateIn, ImageDefinitionUpdateIn
from apps.runners.services.image_definitions import BuildKey, ImageDefinitionService
from common.exceptions import ConflictError, NotFoundError
from tests.apps.runners.factories import create_member, create_org, create_runner

pytestmark = pytest.mark.django_db(transaction=True)


class _Builds:
    """Records the build flows recipe management starts."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    async def activate_image_definition(self, definition_id: uuid.UUID) -> None:
        self.calls.append(("activate_definition", definition_id))

    async def trigger_build_job(
        self,
        *,
        image_definition: ImageDefinition,
        runner: Runner,
        activate: bool = True,
        created_by: User | None = None,
        message: str = "",
    ) -> ImageBuildJob:
        self.calls.append(
            ("trigger", (image_definition.id, runner.id, activate, message))
        )
        job, _ = await ImageBuildJob.objects.aget_or_create(
            image_definition=image_definition, runner=runner
        )
        return job

    def deactivate_runner_image(self, build: ImageBuildJob) -> ImageBuildJob:
        self.calls.append(("deactivate", build.id))
        return build

    async def activate_build_job(
        self,
        build: ImageBuildJob,
        *,
        created_by: User | None = None,
        message: str = "",
    ) -> ImageBuildJob:
        self.calls.append(("activate_build", (build.id, message)))
        return build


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
def member(organization):
    return create_member(organization)


@pytest.fixture
def global_recipe() -> ImageDefinition:
    return ImageDefinition.objects.create(
        name="Global", base_distro="ubuntu:24.04", packages=["git"]
    )


def _create(recipes, user, organization, **fields: object) -> ImageDefinition:
    body = {"name": "Recipe", "base_distro": "ubuntu:24.04", **fields}
    return recipes.create(
        user, organization.id, ImageDefinitionCreateIn.model_validate(body)
    )


def test_only_admins_create_recipes_with_supported_distros(
    recipes, admin, member, organization
):
    created = _create(recipes, admin, organization, packages=["git"])
    assert (created.organization_id, created.created_by_id) == (
        organization.id,
        admin.id,
    )
    with pytest.raises(AdminRoleRequiredError):
        _create(recipes, member, organization)
    with pytest.raises(ConflictError) as unsupported:
        _create(recipes, admin, organization, base_distro="fedora:40")
    assert unsupported.value.code == "unsupported_base_distro"
    with pytest.raises(ImageRecipeValidationError, match="winget package ID"):
        _create(
            recipes, admin, organization, base_distro="windows:11", packages=["a b"]
        )


def test_duplicates_get_the_next_free_copy_name(
    recipes, admin, organization, global_recipe
):
    first = recipes.duplicate(admin, organization.id, global_recipe.id)
    second = recipes.duplicate(admin, organization.id, global_recipe.id)
    named = recipes.duplicate(admin, organization.id, global_recipe.id, name="Mine")
    assert [first.name, second.name, named.name] == [
        "Global",
        "Global (Copy)",
        "Mine",
    ]
    assert first.packages == ["git"]
    assert first.organization_id == organization.id
    with pytest.raises(ImageRecipeValidationError, match="name cannot be empty"):
        recipes.duplicate(admin, organization.id, global_recipe.id, name="  ")


def test_recipes_of_other_organizations_are_invisible(recipes, admin, organization):
    foreign = ImageDefinition.objects.create(
        name="Theirs", base_distro="ubuntu:24.04", organization=create_org()
    )
    with pytest.raises(ImageRecipeNotFoundError, match="Image definition not found"):
        recipes.duplicate(admin, organization.id, foreign.id)
    with pytest.raises(ImageRecipeNotFoundError):
        recipes.list_builds(admin, organization.id, foreign.id)


def test_global_recipes_are_visible_but_not_editable(
    recipes, admin, organization, global_recipe
):
    with pytest.raises(ImageRecipeNotFoundError):
        recipes.update(
            admin,
            organization.id,
            global_recipe.id,
            ImageDefinitionUpdateIn(name="Renamed"),
        )
    assert recipes.list_builds(admin, organization.id, global_recipe.id) == []


def test_updates_validate_the_effective_recipe(recipes, admin, organization):
    recipe = _create(recipes, admin, organization, base_distro="windows:11")
    updated = recipes.update(
        admin, organization.id, recipe.id, ImageDefinitionUpdateIn(packages=["Git.Git"])
    )
    assert updated.packages == ["Git.Git"]
    with pytest.raises(ImageRecipeValidationError, match="environment variable"):
        recipes.update(
            admin,
            organization.id,
            recipe.id,
            ImageDefinitionUpdateIn(env_vars={"1BAD": "x"}),
        )
    linux = _create(
        recipes, admin, organization, name="L", packages=["not a winget id"]
    )
    with pytest.raises(ImageRecipeValidationError, match="winget package ID"):
        recipes.update(
            admin,
            organization.id,
            linux.id,
            ImageDefinitionUpdateIn(base_distro="windows:11"),
        )


async def test_activation_reports_the_recipe_state(
    recipes, builds, admin, organization
):
    recipe = await ImageDefinition.objects.acreate(
        name="Off", base_distro="ubuntu:24.04", organization=organization
    )
    activated = await recipes.activate(admin, organization.id, recipe.id)
    assert activated.id == recipe.id
    assert builds.calls == [("activate_definition", recipe.id)]


async def test_builds_go_only_to_runners_of_the_organization(
    recipes, builds, admin, organization, runner, global_recipe
):
    key = BuildKey(global_recipe.id, runner.id)
    job = await recipes.create_build(
        admin, organization.id, key, activate=False, message="first"
    )
    assert builds.calls == [("trigger", (global_recipe.id, runner.id, False, "first"))]
    foreign = create_runner(create_org())
    with pytest.raises(ImageRecipeNotFoundError, match="Runner not found"):
        await recipes.create_build(
            admin, organization.id, BuildKey(global_recipe.id, foreign.id)
        )
    assert recipes.build_log(admin, organization.id, key) == job.build_log


@pytest.mark.parametrize(
    ("action", "call"),
    [
        (" Deactivate ", "deactivate"),
        ("activate", "activate_build"),
        ("REBUILD", "trigger"),
    ],
)
async def test_build_actions_are_normalized(
    recipes, builds, admin, organization, runner, global_recipe, action, call
):
    await ImageBuildJob.objects.acreate(image_definition=global_recipe, runner=runner)
    key = BuildKey(global_recipe.id, runner.id)
    await recipes.update_build(admin, organization.id, key, action, message="m")
    assert [name for name, _ in builds.calls] == [call]


async def test_unknown_build_actions_and_missing_builds_are_refused(
    recipes, member, admin, organization, runner, global_recipe
):
    key = BuildKey(global_recipe.id, runner.id)
    with pytest.raises(ImageRecipeNotFoundError, match="Runner image build"):
        await recipes.update_build(admin, organization.id, key, "rebuild")
    await ImageBuildJob.objects.acreate(image_definition=global_recipe, runner=runner)
    with pytest.raises(ConflictError, match="action must be one of"):
        await recipes.update_build(admin, organization.id, key, "explode")
    with pytest.raises(AdminRoleRequiredError):
        await recipes.update_build(member, organization.id, key, "rebuild")


def test_build_reads_need_a_membership(recipes, organization, global_recipe, runner):
    outsider = create_member(create_org())
    with pytest.raises(NotFoundError, match="Organization"):
        recipes.list_builds(outsider, organization.id, global_recipe.id)
    with pytest.raises(NotFoundError, match="Organization"):
        recipes.build_log(
            outsider, organization.id, BuildKey(global_recipe.id, runner.id)
        )

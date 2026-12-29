"""Organization-scoped image recipe management.

Owns who may see or change an image definition and its runner builds,
recipe validation and duplicate naming. Recipes and builds are read and
written through the image repositories; runner-facing build orchestration
stays on the injected :class:`RunnerService`. Removal uses ``DeletionService``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async

from apps.accounts.services.admins import is_instance_admin
from apps.organizations.services.organizations import OrganizationService
from apps.runners.domain.guest_os import distro_guest_os, is_supported_base_distro
from apps.runners.exceptions import (
    AdminRoleRequiredError,
    ImageRecipeNotFoundError,
    ImageRecipeValidationError,
)
from apps.runners.repositories.images import (
    ImageBuildJobRepository,
    ImageDefinitionRepository,
)
from apps.runners.repositories.runners import RunnerRepository
from apps.runners.schemas.images import ImageDefinitionCreateIn, ImageDefinitionUpdateIn
from apps.runners.services.image_recipes import validate_recipe
from common.exceptions import ConflictError

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.models.images import ImageBuildJob, ImageDefinition
    from apps.runners.models.runners import Runner
    from apps.runners.services.ports import ImageBuilds

#: Recipe fields an organization admin may set on create and update.
RECIPE_FIELDS = (
    "name",
    "description",
    "base_distro",
    "packages",
    "env_vars",
    "custom_init_script",
    "is_active",
)


@dataclass(frozen=True)
class BuildKey:
    """One recipe's build on one runner."""

    definition_id: uuid.UUID
    runner_id: uuid.UUID


class ImageDefinitionService:
    """Authorize and orchestrate image recipe and runner build requests.

    Global recipes (``organization_id is None``) are visible to every
    organization but only org-owned recipes can be edited or removed.
    """

    def __init__(self, builds: ImageBuilds) -> None:
        self._builds = builds
        self._organizations = OrganizationService()

    # -- Recipes ---------------------------------------------------------

    @staticmethod
    def build_summary(definition: ImageDefinition) -> dict[str, int]:
        """Return per-status runner build counts for a recipe."""
        return ImageDefinitionRepository.build_summary(definition)

    def list_visible(
        self, user: User, organization_id: uuid.UUID
    ) -> list[ImageDefinition]:
        """List global and org-owned recipes that are not deleted."""
        self._organizations.require_membership(user, organization_id)
        return list(ImageDefinitionRepository.list_by_org(organization_id))

    def create(
        self, user: User, organization_id: uuid.UUID, recipe: ImageDefinitionCreateIn
    ) -> ImageDefinition:
        """Create an org-owned recipe without requesting a build."""
        self._require_admin(user, organization_id)
        self._validate_base_distro(recipe.base_distro)
        validate_recipe(recipe.base_distro, recipe.packages, recipe.env_vars)
        return ImageDefinitionRepository.create(
            organization_id=organization_id,
            created_by=user,
            **recipe.model_dump(include=set(RECIPE_FIELDS)),
        )

    def duplicate(
        self,
        user: User,
        organization_id: uuid.UUID,
        definition_id: uuid.UUID,
        name: str | None = None,
    ) -> ImageDefinition:
        """Copy a visible recipe into the organization under a unique name."""
        self._require_admin(user, organization_id)
        source = self._visible_definition(definition_id, organization_id)
        if name is not None and not name.strip():
            raise ImageRecipeValidationError("name cannot be empty")
        return ImageDefinitionRepository.create(
            organization_id=organization_id,
            created_by=user,
            name=ImageDefinitionRepository.copy_name(
                name or source.name, organization_id
            ),
            description=source.description,
            base_distro=source.base_distro,
            packages=list(source.packages or []),
            env_vars=dict(source.env_vars or {}),
            custom_init_script=source.custom_init_script,
            is_active=source.is_active,
        )

    def update(
        self,
        user: User,
        organization_id: uuid.UUID,
        definition_id: uuid.UUID,
        changes: ImageDefinitionUpdateIn,
    ) -> ImageDefinition:
        """Apply the given non-``None`` recipe fields; never auto-builds."""
        definition = self._owned_definition_for_admin(
            user, organization_id, definition_id
        )
        base_distro = changes.base_distro or definition.base_distro
        self._validate_base_distro(base_distro)
        if distro_guest_os(base_distro) != distro_guest_os(
            definition.base_distro
        ) and ImageDefinitionRepository.has_versions(definition.id):
            # Every version of an image line runs the same operating system.
            raise ConflictError(
                "The operating system of a built image cannot change",
                code="image_os_immutable",
            )
        if any(
            value is not None
            for value in (changes.base_distro, changes.packages, changes.env_vars)
        ):
            validate_recipe(
                base_distro,
                definition.packages or []
                if changes.packages is None
                else changes.packages,
                definition.env_vars or {}
                if changes.env_vars is None
                else changes.env_vars,
            )
        return ImageDefinitionRepository.update_recipe(
            definition.id, changes.model_dump(include=set(RECIPE_FIELDS))
        )

    async def activate(
        self, user: User, organization_id: uuid.UUID, definition_id: uuid.UUID
    ) -> ImageDefinition:
        """Make a deactivated recipe selectable again and return its state.

        A recipe deleted meanwhile is reported as not found.
        """
        definition = await sync_to_async(self._owned_definition_for_admin)(
            user, organization_id, definition_id
        )
        await self._builds.activate_image_definition(definition.id)
        activated = await sync_to_async(ImageDefinitionRepository.get_by_id)(
            definition.id
        )
        if activated is None:
            raise ImageRecipeNotFoundError("Image definition")
        return activated

    # -- Runner builds ---------------------------------------------------

    def list_builds(
        self, user: User, organization_id: uuid.UUID, definition_id: uuid.UUID
    ) -> list[ImageBuildJob]:
        """List a visible recipe's runner builds (``build_log`` deferred)."""
        self._organizations.require_membership(user, organization_id)
        self._visible_definition(definition_id, organization_id)
        return list(
            ImageBuildJobRepository.list_for_definition(
                definition_id, organization_id=organization_id
            )
        )

    def build_log(self, user: User, organization_id: uuid.UUID, key: BuildKey) -> str:
        """Return the stored build log tail of one runner build."""
        self._organizations.require_membership(user, organization_id)
        self._visible_definition(key.definition_id, organization_id)
        return self._build(key, organization_id).build_log

    async def create_build(
        self,
        user: User,
        organization_id: uuid.UUID,
        key: BuildKey,
        *,
        activate: bool = True,
        message: str = "",
    ) -> ImageBuildJob:
        """Assign a visible recipe to a runner serving the org and request a build."""
        definition, runner = await sync_to_async(self._build_target)(
            user, organization_id, key
        )
        return await self._builds.trigger_build_job(
            image_definition=definition,
            runner=runner,
            activate=activate,
            created_by=user,
            message=message,
        )

    async def update_build(
        self,
        user: User,
        organization_id: uuid.UUID,
        key: BuildKey,
        action: str,
        *,
        message: str = "",
    ) -> ImageBuildJob:
        """Apply ``deactivate``, ``activate`` or ``rebuild`` to a runner build."""
        build = await sync_to_async(self._build_for_admin)(user, organization_id, key)
        action = action.strip().lower()
        if action == "deactivate":
            return await sync_to_async(self._builds.deactivate_runner_image)(build)
        if action == "activate":
            return await self._builds.activate_build_job(
                build, created_by=user, message=message
            )
        if action == "rebuild":
            return await self._builds.trigger_build_job(
                image_definition=build.image_definition,
                runner=build.runner,
                activate=True,
                created_by=user,
                message=message,
            )
        raise ConflictError("action must be one of: deactivate, activate, rebuild")

    # -- Access and validation -------------------------------------------

    def _require_admin(self, user: User, organization_id: uuid.UUID) -> None:
        self._organizations.require_membership(user, organization_id)
        if self._organizations.get_user_role(user, organization_id) != "admin":
            raise AdminRoleRequiredError()

    @staticmethod
    def _visible_definition(
        definition_id: uuid.UUID, organization_id: uuid.UUID
    ) -> ImageDefinition:
        definition = ImageDefinitionRepository.get_by_id_and_org(
            definition_id, organization_id
        )
        if definition is None:
            raise ImageRecipeNotFoundError("Image definition")
        return definition

    def _owned_definition_for_admin(
        self, user: User, organization_id: uuid.UUID, definition_id: uuid.UUID
    ) -> ImageDefinition:
        self._require_admin(user, organization_id)
        definition = self._visible_definition(definition_id, organization_id)
        if definition.organization_id != organization_id:
            raise ImageRecipeNotFoundError("Image definition")
        return definition

    @staticmethod
    def _build(key: BuildKey, organization_id: uuid.UUID) -> ImageBuildJob:
        build = ImageBuildJobRepository.get_for_org(
            key.definition_id, key.runner_id, organization_id
        )
        if build is None:
            raise ImageRecipeNotFoundError("Runner image build")
        return build

    def _require_build_admin(
        self, user: User, organization_id: uuid.UUID, owner_id: uuid.UUID | None
    ) -> None:
        """Org admins change their builds; instance admins the instance's.

        A global recipe's build on an instance runner (owner ``None``) serves
        every organization, so only an instance admin changes it.
        """
        if owner_id is not None:
            self._require_admin(user, organization_id)
        elif not is_instance_admin(user):
            raise AdminRoleRequiredError()

    def _require_some_admin(self, user: User, organization_id: uuid.UUID) -> None:
        """Refuse members who administer neither the organization nor the instance."""
        self._organizations.require_membership(user, organization_id)
        if not is_instance_admin(user) and (
            self._organizations.get_user_role(user, organization_id) != "admin"
        ):
            raise AdminRoleRequiredError()

    def _build_for_admin(
        self, user: User, organization_id: uuid.UUID, key: BuildKey
    ) -> ImageBuildJob:
        self._require_some_admin(user, organization_id)
        build = self._build(key, organization_id)
        self._require_build_admin(user, organization_id, build.owner_organization_id)
        return build

    def _build_target(
        self, user: User, organization_id: uuid.UUID, key: BuildKey
    ) -> tuple[ImageDefinition, Runner]:
        self._require_some_admin(user, organization_id)
        definition = self._visible_definition(key.definition_id, organization_id)
        runner = RunnerRepository.get_by_id(key.runner_id)
        if runner is None or not runner.serves(organization_id):
            raise ImageRecipeNotFoundError("Runner")
        owner = definition.organization_id
        self._require_build_admin(
            user,
            organization_id,
            owner if owner is not None else runner.organization_id,
        )
        return definition, runner

    @staticmethod
    def _validate_base_distro(base_distro: str | None) -> None:
        if not is_supported_base_distro(base_distro):
            raise ConflictError(
                "Image definitions require an ubuntu:<version> or windows:11 "
                "base distro",
                code="unsupported_base_distro",
            )

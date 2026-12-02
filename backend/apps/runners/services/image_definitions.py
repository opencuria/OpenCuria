"""Organization-scoped image recipe management.

Owns who may see or change an image definition and its runner builds,
recipe validation and duplicate naming. Recipes and builds are read and
written through the image repositories; runner-facing build orchestration
stays on the injected :class:`RunnerService`. Removal uses ``DeletionService``.
"""

from __future__ import annotations

import uuid
from typing import Any

from asgiref.sync import sync_to_async

from apps.organizations.services import OrganizationService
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
from apps.runners.services.image_recipes import validate_recipe
from common.exceptions import ConflictError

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


class ImageDefinitionService:
    """Authorize and orchestrate image recipe and runner build requests.

    Global recipes (``organization_id is None``) are visible to every
    organization but only org-owned recipes can be edited or removed.
    """

    def __init__(self, runner_service: Any) -> None:
        self._runner_service = runner_service
        self._organizations = OrganizationService()

    # -- Recipes ---------------------------------------------------------

    @staticmethod
    def build_summary(definition) -> dict[str, int]:
        """Return per-status runner build counts for a recipe."""
        return ImageDefinitionRepository.build_summary(definition)

    def list_visible(self, user, organization_id: uuid.UUID) -> list:
        """List global and org-owned recipes that are not deleted."""
        self._organizations.require_membership(user, organization_id)
        return list(ImageDefinitionRepository.list_by_org(organization_id))

    def create(self, user, organization_id: uuid.UUID, recipe: dict[str, Any]):
        """Create an org-owned recipe without requesting a build."""
        self._require_admin(user, organization_id)
        self._validate_base_distro(recipe["base_distro"])
        validate_recipe(recipe["base_distro"], recipe["packages"], recipe["env_vars"])
        return ImageDefinitionRepository.create(
            organization_id=organization_id,
            created_by=user,
            **{field: recipe[field] for field in RECIPE_FIELDS},
        )

    def duplicate(
        self,
        user,
        organization_id: uuid.UUID,
        definition_id: uuid.UUID,
        name: str | None = None,
    ):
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
        user,
        organization_id: uuid.UUID,
        definition_id: uuid.UUID,
        values: dict[str, Any],
    ):
        """Apply the given non-``None`` recipe fields; never auto-builds."""
        definition = self._owned_definition_for_admin(
            user, organization_id, definition_id
        )
        base_distro = values.get("base_distro") or definition.base_distro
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
            values.get(field) is not None
            for field in ("base_distro", "packages", "env_vars")
        ):
            validate_recipe(
                base_distro,
                self._value_or(values, "packages", definition.packages or []),
                self._value_or(values, "env_vars", definition.env_vars or {}),
            )
        return ImageDefinitionRepository.update_recipe(
            definition.id,
            {field: values[field] for field in RECIPE_FIELDS if field in values},
        )

    async def activate(
        self, user, organization_id: uuid.UUID, definition_id: uuid.UUID
    ):
        """Make a deactivated recipe selectable again and return its state."""
        definition = await sync_to_async(self._owned_definition_for_admin)(
            user, organization_id, definition_id
        )
        await self._runner_service.image_lifecycle.activate_image_definition(
            definition.id
        )
        return await sync_to_async(ImageDefinitionRepository.get_by_id)(definition.id)

    # -- Runner builds ---------------------------------------------------

    def list_builds(
        self, user, organization_id: uuid.UUID, definition_id: uuid.UUID
    ) -> list:
        """List a visible recipe's runner builds (``build_log`` deferred)."""
        self._organizations.require_membership(user, organization_id)
        self._visible_definition(definition_id, organization_id)
        return list(
            ImageBuildJobRepository.list_for_definition(
                definition_id, organization_id=organization_id
            )
        )

    def build_log(
        self,
        user,
        organization_id: uuid.UUID,
        definition_id: uuid.UUID,
        runner_id: uuid.UUID,
    ) -> str:
        """Return the stored build log tail of one runner build."""
        self._organizations.require_membership(user, organization_id)
        self._visible_definition(definition_id, organization_id)
        return self._build(definition_id, runner_id, organization_id).build_log

    async def create_build(
        self,
        user,
        organization_id: uuid.UUID,
        definition_id: uuid.UUID,
        runner_id: uuid.UUID,
        *,
        activate: bool = True,
        message: str = "",
    ):
        """Assign a visible recipe to an org runner and request its build."""
        definition, runner = await sync_to_async(self._build_target)(
            user, organization_id, definition_id, runner_id
        )
        return await self._runner_service.image_lifecycle.trigger_build_job(
            image_definition=definition,
            runner=runner,
            activate=activate,
            created_by=user,
            message=message,
        )

    async def update_build(
        self,
        user,
        organization_id: uuid.UUID,
        definition_id: uuid.UUID,
        runner_id: uuid.UUID,
        action: str,
        *,
        message: str = "",
    ):
        """Apply ``deactivate``, ``activate`` or ``rebuild`` to a runner build."""
        build = await sync_to_async(self._build_for_admin)(
            user, organization_id, definition_id, runner_id
        )
        action = action.strip().lower()
        if action == "deactivate":
            return await sync_to_async(
                self._runner_service.image_lifecycle.deactivate_runner_image
            )(build)
        if action == "activate":
            return await self._runner_service.image_lifecycle.activate_build_job(
                build, created_by=user, message=message
            )
        if action == "rebuild":
            return await self._runner_service.image_lifecycle.trigger_build_job(
                image_definition=build.image_definition,
                runner=build.runner,
                activate=True,
                created_by=user,
                message=message,
            )
        raise ConflictError("action must be one of: deactivate, activate, rebuild")

    # -- Access and validation -------------------------------------------

    def _require_admin(self, user, organization_id: uuid.UUID) -> None:
        self._organizations.require_membership(user, organization_id)
        if self._organizations.get_user_role(user, organization_id) != "admin":
            raise AdminRoleRequiredError()

    @staticmethod
    def _visible_definition(definition_id: uuid.UUID, organization_id: uuid.UUID):
        definition = ImageDefinitionRepository.get_by_id_and_org(
            definition_id, organization_id
        )
        if definition is None:
            raise ImageRecipeNotFoundError("Image definition")
        return definition

    def _owned_definition_for_admin(
        self, user, organization_id: uuid.UUID, definition_id: uuid.UUID
    ):
        self._require_admin(user, organization_id)
        definition = self._visible_definition(definition_id, organization_id)
        if definition.organization_id != organization_id:
            raise ImageRecipeNotFoundError("Image definition")
        return definition

    @staticmethod
    def _build(
        definition_id: uuid.UUID, runner_id: uuid.UUID, organization_id: uuid.UUID
    ):
        build = ImageBuildJobRepository.get_for_org(
            definition_id, runner_id, organization_id
        )
        if build is None:
            raise ImageRecipeNotFoundError("Runner image build")
        return build

    def _build_for_admin(
        self,
        user,
        organization_id: uuid.UUID,
        definition_id: uuid.UUID,
        runner_id: uuid.UUID,
    ):
        self._require_admin(user, organization_id)
        return self._build(definition_id, runner_id, organization_id)

    def _build_target(
        self,
        user,
        organization_id: uuid.UUID,
        definition_id: uuid.UUID,
        runner_id: uuid.UUID,
    ):
        self._require_admin(user, organization_id)
        definition = self._visible_definition(definition_id, organization_id)
        runner = RunnerRepository.get_by_id(runner_id)
        if runner is None or runner.organization_id != organization_id:
            raise ImageRecipeNotFoundError("Runner")
        return definition, runner

    @staticmethod
    def _value_or(values: dict[str, Any], field: str, default: Any) -> Any:
        """The requested value of a partial update, else the stored one."""
        value = values.get(field)
        return default if value is None else value

    @staticmethod
    def _validate_base_distro(base_distro: str | None) -> None:
        if not is_supported_base_distro(base_distro):
            raise ConflictError(
                "Image definitions require an ubuntu:<version> or windows:11 "
                "base distro",
                code="unsupported_base_distro",
            )

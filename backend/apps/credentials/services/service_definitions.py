"""Credential service definitions and their organization activations."""

from __future__ import annotations

import re
import uuid
from dataclasses import replace

from django.db.models import QuerySet
from django.utils.text import slugify

from apps.accounts.models import User
from apps.credentials.domain import ServiceDefinition
from apps.credentials.enums import CredentialType
from apps.credentials.models import CredentialService
from apps.credentials.oauth.metadata import validate_oauth_server_url
from apps.credentials.repositories.credentials import (
    CredentialServiceRepository,
    OrgCredentialServiceActivationRepository,
)
from common.exceptions import NotFoundError

_ENV_VAR = re.compile(r"[A-Z_][A-Z0-9_]*")


class CredentialServiceSvc:
    """Business logic for the credential service catalog."""

    def __init__(self) -> None:
        self.services = CredentialServiceRepository

    def list_services(
        self, *, org_id: uuid.UUID | None = None, user: User | None = None
    ) -> QuerySet[CredentialService]:
        """Return visible credential service definitions, including OAuth.

        With *user*, their personal services are included.
        """
        if org_id is None:
            return self.services.list_all()
        return self.services.list_visible_to_org(
            org_id, None if user is None else user.id
        )

    def get_service(
        self,
        service_id: uuid.UUID,
        *,
        org_id: uuid.UUID | None = None,
        user: User | None = None,
    ) -> CredentialService:
        """Return a single credential service or raise."""
        if org_id is not None:
            svc = self.services.get_visible_by_id(
                service_id, org_id, None if user is None else user.id
            )
        else:
            svc = self.services.get_by_id(service_id)
        if svc is None:
            raise NotFoundError("CredentialService", str(service_id))
        return svc

    def create_secret_service(
        self,
        *,
        name: str,
        env_var_name: str,
        owner: User | None = None,
        organization_id: uuid.UUID | None = None,
        description: str = "",
    ) -> CredentialService:
        """Create a plain secret (``env``) service for a plugin.

        Personal (*owner*) or organization services; organization services
        are activated right away. Name and slug get a numeric suffix when
        taken in that scope.
        """
        env = re.sub(r"[^A-Z0-9_]", "_", (env_var_name or "").strip().upper())
        if not env or not re.match(r"[A-Z_]", env[0]):
            env = f"SECRET_{env}".rstrip("_")
        base = slugify(name) or slugify(env) or "secret"
        slug, index = base[:240], 2
        while self._slug_taken(slug, owner=owner, organization_id=organization_id):
            slug, index = f"{base[:236]}-{index}", index + 1
        service = self.services.create(
            ServiceDefinition(
                name=name.strip()[:255] or env,
                slug=slug,
                description=description.strip(),
                credential_type=CredentialType.ENV,
                env_var_name=env,
            ),
            organization_id=None if owner is not None else organization_id,
            owner=owner,
        )
        if owner is None and organization_id is not None:
            OrgCredentialServiceActivationRepository.ensure_activated(
                organization_id, [service.id]
            )
        return service

    def _slug_taken(
        self, slug: str, *, owner: User | None, organization_id: uuid.UUID | None
    ) -> bool:
        """Whether the scope of a new service already uses *slug*.

        The scope is personal (*owner*), the organization, or else global.
        """
        if owner is not None:
            return self.services.get_personal_by_slug(slug, owner.id) is not None
        if organization_id is None:
            return self.services.get_global_by_slug(slug) is not None
        return self.services.get_org_by_slug(slug, organization_id) is not None

    def create_service(
        self, definition: ServiceDefinition, *, organization_id: uuid.UUID | None = None
    ) -> CredentialService:
        """Create a credential service with validation.

        Global services (organization_id None) enforce a globally unique
        slug; org-owned services enforce uniqueness per org + slug.
        """
        name = definition.name.strip()
        if not name:
            raise ValueError("Name is required")
        slug = slugify(definition.slug.strip() or name)
        if not slug:
            raise ValueError("Slug cannot be empty")
        if self._slug_taken(slug, owner=None, organization_id=organization_id):
            suffix = "" if organization_id is None else " in this organization"
            raise ValueError(f"Credential service slug '{slug}' already exists{suffix}")
        injection = self._validated_injection(definition)
        return self.services.create(
            replace(
                injection,
                name=name,
                slug=slug,
                description=definition.description.strip(),
                label=definition.label.strip(),
            ),
            organization_id=organization_id,
        )

    def _validated_injection(self, definition: ServiceDefinition) -> ServiceDefinition:
        """Return *definition* with only the injection field its type uses.

        Raises:
            ValueError: The type is unknown or its injection field is invalid.
        """
        credential_type = definition.credential_type
        if credential_type not in CredentialType.values or credential_type in {
            CredentialType.PROVIDER_SECRET,
            CredentialType.WEBSITE_LOGIN,  # One built-in service (catalog).
        }:
            raise ValueError("Invalid credential type")
        bare = replace(definition, env_var_name="", target_path="", oauth_server_url="")
        if credential_type == CredentialType.MCP_OAUTH:
            return replace(
                bare,
                oauth_server_url=validate_oauth_server_url(definition.oauth_server_url),
            )
        if definition.oauth_server_url.strip():
            raise ValueError("oauth_server_url is only valid for MCP OAuth services")
        if credential_type == CredentialType.ENV:
            env = definition.env_var_name.strip().upper()
            if not env:
                raise ValueError("env_var_name is required for env credentials")
            if not _ENV_VAR.fullmatch(env):
                raise ValueError(
                    "env_var_name must be a valid environment variable name"
                )
            return replace(bare, env_var_name=env)
        if credential_type == CredentialType.FILE:
            target_path = definition.target_path.strip()
            if not target_path:
                raise ValueError("target_path is required for file credentials")
            self._validate_target_path(target_path)
            return replace(bare, target_path=target_path)
        return bare

    def _validate_target_path(self, target_path: str) -> None:
        """Validate a workspace file target path."""
        if "\x00" in target_path:
            raise ValueError("target_path must not contain null bytes")

        normalized = target_path.strip()
        if not normalized:
            raise ValueError("target_path is required for file credentials")
        if normalized in {"~", "${HOME}", "/"} or normalized.endswith("/"):
            raise ValueError("target_path must point to a file path")

        path_without_home = normalized
        if normalized.startswith("~/"):
            path_without_home = normalized[2:]
        elif normalized.startswith("${HOME}/"):
            path_without_home = normalized[len("${HOME}/") :]
        elif normalized.startswith("/"):
            path_without_home = normalized[1:]

        # Split by hand: PurePosixPath drops empty and "." segments silently.
        if any(part in {"", ".", ".."} for part in path_without_home.split("/")):
            raise ValueError("target_path must not contain empty, '.' or '..' segments")


class OrgCredentialServiceActivationSvc:
    """Business logic for org credential-service activations."""

    def __init__(self) -> None:
        self.activations = OrgCredentialServiceActivationRepository

    def activated_service_ids(self, org_id: uuid.UUID) -> set[uuid.UUID]:
        """Return activated service IDs for the org."""
        return self.activations.activated_service_ids(org_id)

    def activate_global_services(self, org_id: uuid.UUID) -> None:
        """Activate all global services, including OAuth services (idempotent)."""
        self.activations.activate_all_global(org_id)

    def set_activation(
        self, *, org_id: uuid.UUID, service: CredentialService, active: bool
    ) -> bool:
        """Activate or deactivate a service for the org and return the new state.

        Activation gates new credentials of the service; existing credentials
        and plugin requirements stay untouched.
        """
        if active:
            self.activations.ensure_activated(org_id, [service.id])
            return True
        self.activations.deactivate(org_id, service.id)
        return False

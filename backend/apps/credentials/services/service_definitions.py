"""Credential service definitions and their organization activations."""

from __future__ import annotations

import re
import uuid
from pathlib import PurePosixPath

from django.utils.text import slugify

from apps.credentials.enums import CredentialType
from apps.credentials.oauth.metadata import validate_oauth_server_url
from apps.credentials.repositories.credentials import (
    CredentialServiceRepository,
    OrgCredentialServiceActivationRepository,
)
from common.exceptions import NotFoundError


class CredentialServiceSvc:
    """Business logic for the credential service catalog."""

    def __init__(self) -> None:
        self.services = CredentialServiceRepository

    def list_services(self, *, org_id: uuid.UUID | None = None, user=None):
        """Return visible credential service definitions, including OAuth.

        With *user*, their personal services are included.
        """
        return (
            self.services.list_all()
            if org_id is None
            else self.services.list_visible_to_org(org_id, getattr(user, "id", None))
        )

    def get_service(
        self, service_id: uuid.UUID, *, org_id: uuid.UUID | None = None, user=None
    ):
        """Return a single credential service or raise."""
        if org_id is not None:
            svc = self.services.get_visible_by_id(
                service_id, org_id, getattr(user, "id", None)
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
        owner=None,
        organization_id: uuid.UUID | None = None,
        description: str = "",
    ):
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
        while (
            self.services.get_personal_by_slug(slug, owner.id)
            if owner is not None
            else self.services.get_org_by_slug(slug, organization_id)
        ):
            slug, index = f"{base[:236]}-{index}", index + 1
        service = self.services.create(
            name=name.strip()[:255] or env,
            slug=slug,
            description=description.strip(),
            credential_type=CredentialType.ENV,
            env_var_name=env,
            target_path="",
            label="",
            organization_id=None if owner is not None else organization_id,
            owner=owner,
        )
        if owner is None and organization_id is not None:
            OrgCredentialServiceActivationRepository.ensure_activated(
                organization_id, [service.id]
            )
        return service

    def create_service(
        self,
        *,
        name: str,
        slug: str,
        description: str,
        credential_type: str,
        env_var_name: str,
        target_path: str,
        label: str,
        organization_id: uuid.UUID | None = None,
        oauth_server_url: str = "",
    ):
        """Create a credential service with validation.

        Global services (organization_id None) enforce a globally unique
        slug; org-owned services enforce uniqueness per org + slug.
        """
        name = name.strip()
        if not name:
            raise ValueError("Name is required")

        normalized_slug = slugify(slug.strip() if slug.strip() else name)
        if not normalized_slug:
            raise ValueError("Slug cannot be empty")
        if organization_id is None:
            if self.services.get_global_by_slug(normalized_slug):
                raise ValueError(
                    f"Credential service slug '{normalized_slug}' already exists"
                )
        elif self.services.get_org_by_slug(normalized_slug, organization_id):
            raise ValueError(
                f"Credential service slug '{normalized_slug}' already exists "
                "in this organization"
            )

        if (
            credential_type not in CredentialType.values
            or credential_type == CredentialType.PROVIDER_SECRET
        ):
            raise ValueError("Invalid credential type")
        if credential_type == CredentialType.MCP_OAUTH:
            cleaned_server_url = validate_oauth_server_url(oauth_server_url)
            cleaned_env = ""
            cleaned_target_path = ""
            return self.services.create(
                name=name,
                slug=normalized_slug,
                description=description.strip(),
                credential_type=credential_type,
                env_var_name=cleaned_env,
                target_path=cleaned_target_path,
                label=label.strip(),
                organization_id=organization_id,
                oauth_server_url=cleaned_server_url,
            )

        if oauth_server_url.strip():
            raise ValueError("oauth_server_url is only valid for MCP OAuth services")
        cleaned_env = env_var_name.strip().upper()
        cleaned_target_path = target_path.strip()
        if credential_type == CredentialType.ENV:
            if not cleaned_env:
                raise ValueError("env_var_name is required for env credentials")
            if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", cleaned_env):
                raise ValueError(
                    "env_var_name must be a valid environment variable name"
                )
            cleaned_target_path = ""
        elif credential_type == CredentialType.FILE:
            cleaned_env = ""
            if not cleaned_target_path:
                raise ValueError("target_path is required for file credentials")
            self._validate_target_path(cleaned_target_path)
        else:
            cleaned_env = ""
            cleaned_target_path = ""

        return self.services.create(
            name=name,
            slug=normalized_slug,
            description=description.strip(),
            credential_type=credential_type,
            env_var_name=cleaned_env,
            target_path=cleaned_target_path,
            label=label.strip(),
            organization_id=organization_id,
        )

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

        if any(
            part in {"", ".", ".."} for part in PurePosixPath(path_without_home).parts
        ):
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

    def set_activation(self, *, org_id: uuid.UUID, service, active: bool) -> bool:
        """Activate or deactivate a service for the org and return the new state.

        Activation gates new credentials of the service; existing credentials
        and plugin requirements stay untouched.
        """
        if active:
            self.activations.ensure_activated(org_id, [service.id])
            return True
        self.activations.deactivate(org_id, service.id)
        return False

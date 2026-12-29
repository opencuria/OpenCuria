"""Credential links of a plugin: validate requests, store values, persist links."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypedDict

from apps.accounts.models import User
from apps.credentials.models import Credential, CredentialService
from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.services.service_definitions import CredentialServiceSvc
from apps.plugins.models import SCOPE_ORGANIZATION, SCOPE_PERSONAL, Plugin
from apps.plugins.repositories.plugins import PluginCredentialRequirementRepository
from apps.plugins.services.validation import (
    Payload,
    is_payload,
    normalize_requirement_key,
)
from common.exceptions import ConflictError

#: The longest secret a plugin requirement may store as a credential.
MAX_VALUE_LENGTH = 64 * 1024


class PreparedRequirement(TypedDict):
    """A validated credential requirement, its service and optional credential.

    ``value`` is a secret to store as a new credential of the service.
    """

    key: str
    description: str
    required: bool
    service: CredentialService
    credential: Credential | None
    value: str | None


@dataclass(frozen=True)
class _Owner:
    """Whose plugin the requirements belong to: the editor, org and scope."""

    org_id: uuid.UUID
    user: User
    scope: str

    @property
    def personal(self) -> bool:
        return self.scope == SCOPE_PERSONAL


def _requirement_value(item: Payload, key: str) -> str | None:
    """Return the secret a requirement carries, if any."""
    value = item.get("value")
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError(f"Credential '{key}' needs a non-empty value")
    if len(value) > MAX_VALUE_LENGTH:
        raise ValueError(f"Credential '{key}' value is too long")
    return value


def _uuid_field(item: Payload, field: str, error: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(item.get(field) or ""))
    except ValueError:
        raise ValueError(error) from None


class PluginRequirementService:
    """Prepare and persist the credential requirements of one plugin."""

    def __init__(self) -> None:
        self.requirements = PluginCredentialRequirementRepository

    def prepare(
        self,
        raw_requirements: Sequence[object],
        *,
        org_id: uuid.UUID,
        user: User,
        scope: str = SCOPE_ORGANIZATION,
    ) -> list[PreparedRequirement]:
        """Validate the credential links of a plugin before anything is written.

        Each entry names a visible credential service (``service_id``) or a
        new secret service to create (``new_service``: name, env var), and
        optionally the credential the plugin always uses (``credential_id``)
        and/or a ``value`` to store as that credential. New services are
        created here (inside the caller's transaction) so the remaining
        validation sees real services; values are stored on persist.
        """
        owner = _Owner(org_id, user, scope)
        prepared: list[PreparedRequirement] = []
        seen_keys: set[str] = set()
        seen_services: set[uuid.UUID] = set()
        for raw in raw_requirements:
            item: Payload = raw if is_payload(raw) else {}
            key = normalize_requirement_key(str(item.get("key") or ""))
            if key in seen_keys:
                raise ConflictError(f"Duplicate credential requirement key '{key}'")
            seen_keys.add(key)
            requirement = self._prepare_one(item, key, owner, seen_services)
            prepared.append(requirement)
        return prepared

    def _prepare_one(
        self, item: Payload, key: str, owner: _Owner, seen_services: set[uuid.UUID]
    ) -> PreparedRequirement:
        """Validate one requirement entry (creating a new service if asked)."""
        description = str(item.get("description") or "").strip()
        if len(description) > 2000:
            raise ValueError("Credential requirement description is too long")
        value = _requirement_value(item, key)
        service = self._service(item, key, description, owner)
        if owner.scope == SCOPE_ORGANIZATION and service.owner_id is not None:
            raise ValueError(
                "Organization plugins cannot use personal credential services"
            )
        if service.credential_type == "website_login":
            raise ValueError(
                "Website logins are filled by browser_login and cannot be "
                "plugin requirements"
            )
        if service.id in seen_services:
            raise ConflictError("Duplicate credential service in requirements")
        seen_services.add(service.id)
        credential = (
            self._linked_credential(item, service, owner)
            if item.get("credential_id")
            else None
        )
        if value is not None and service.credential_type in {"mcp_oauth", "ssh_key"}:
            raise ValueError(
                f"Credential '{key}' of type {service.credential_type} cannot "
                "take a value here; connect or create it under Credentials"
            )
        return PreparedRequirement(
            key=key,
            description=description,
            required=bool(item.get("required", True)),
            service=service,
            credential=credential,
            value=value,
        )

    @staticmethod
    def _service(
        item: Payload, key: str, description: str, owner: _Owner
    ) -> CredentialService:
        """Return the visible service a requirement names, or a new secret one."""
        new_service = item.get("new_service")
        if not new_service:
            service_id = _uuid_field(
                item,
                "service_id",
                f"Credential '{key}' needs service_id or new_service",
            )
            return CredentialServiceSvc().get_service(
                service_id, org_id=owner.org_id, user=owner.user
            )
        spec: Payload = new_service if is_payload(new_service) else {}
        return CredentialServiceSvc().create_secret_service(
            name=str(spec.get("name") or key),
            env_var_name=str(spec.get("env_var_name") or key),
            description=description,
            owner=owner.user if owner.personal else None,
            organization_id=None if owner.personal else owner.org_id,
        )

    def _linked_credential(
        self, item: Payload, service: CredentialService, owner: _Owner
    ) -> Credential:
        """Return the credential of *service* the plugin always uses."""
        credential_id = _uuid_field(
            item, "credential_id", "credential_id must be a UUID"
        )
        credential = CredentialSvc().get_visible_credential(
            credential_id, user=owner.user, org_id=owner.org_id
        )
        if credential.service_id != service.id:
            raise ValueError(
                f"Credential '{credential.name}' does not belong to the "
                f"credential service '{service.name}'"
            )
        self._assert_credential_scope(
            credential, scope=owner.scope, org_id=owner.org_id
        )
        return credential

    @staticmethod
    def _assert_credential_scope(
        credential: Credential, *, scope: str, org_id: uuid.UUID
    ) -> None:
        """Organization plugins share organization credentials only."""
        if scope == SCOPE_ORGANIZATION and credential.organization_id != org_id:
            raise ValueError(
                "Organization plugins can only use organization credentials; "
                "personal credentials stay with their owner"
            )

    def store_values(
        self,
        plugin: Plugin,
        prepared: list[PreparedRequirement],
        *,
        org_id: uuid.UUID,
        user: User,
    ) -> None:
        """Store entered values as new credentials and link them to the plugin.

        A value always becomes a new credential (personal for personal
        plugins, an organization credential for organization plugins) and
        replaces the linked one; existing credential values change only
        through the credentials API, never through a plugin.
        """
        credential_svc = CredentialSvc()
        personal = plugin.owner_id is not None
        for item in prepared:
            value = item["value"]
            if value is None:
                continue
            label = item["service"].env_var_name or item["key"]
            name = f"{plugin.name}: {label}"[:255]
            item["credential"] = (
                credential_svc.create_personal_credential(
                    service_id=item["service"].id,
                    name=name,
                    value=value,
                    user=user,
                    org_id=org_id,
                )
                if personal
                else credential_svc.create_org_credential(
                    organization_id=org_id,
                    service_id=item["service"].id,
                    name=name,
                    value=value,
                    user=user,
                )
            )

    def create(self, plugin: Plugin, prepared: list[PreparedRequirement]) -> None:
        """Persist the plugin's credential links."""
        self.requirements.bulk_create_for_plugin(plugin, prepared)

    def replace(self, plugin: Plugin, prepared: list[PreparedRequirement]) -> None:
        """Replace the plugin's credential links (services stay)."""
        self.requirements.delete_for_plugin(plugin.id)
        self.create(plugin, prepared)

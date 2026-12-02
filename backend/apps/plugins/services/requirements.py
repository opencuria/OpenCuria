"""Credential links of a plugin: validate requests, store values, persist links."""

from __future__ import annotations

import uuid
from typing import Any

from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.services.service_definitions import CredentialServiceSvc
from apps.plugins.models import SCOPE_ORGANIZATION, SCOPE_PERSONAL, Plugin
from apps.plugins.repositories.plugins import PluginCredentialRequirementRepository
from apps.plugins.services.validation import normalize_requirement_key
from common.exceptions import ConflictError


class PluginRequirementService:
    """Prepare and persist the credential requirements of one plugin."""

    def __init__(self) -> None:
        self.requirements = PluginCredentialRequirementRepository

    def prepare(
        self,
        raw_requirements: list[dict],
        *,
        org_id: uuid.UUID,
        user: Any = None,
        scope: str = SCOPE_ORGANIZATION,
    ) -> list[dict]:
        """Validate the credential links of a plugin before anything is written.

        Each entry names a visible credential service (``service_id``) or a
        new secret service to create (``new_service``: name, env var), and
        optionally the credential the plugin always uses (``credential_id``)
        and/or a ``value`` to store as that credential. New services are
        created here (inside the caller's transaction) so the remaining
        validation sees real services; values are stored on persist.
        """
        credential_svc = CredentialSvc()
        prepared, seen_keys, seen_services = [], set(), set()
        for raw in raw_requirements:
            item = dict(raw) if isinstance(raw, dict) else {}
            key = normalize_requirement_key(item.get("key", ""))
            if key in seen_keys:
                raise ConflictError(f"Duplicate credential requirement key '{key}'")
            seen_keys.add(key)
            description = (item.get("description") or "").strip()
            if len(description) > 2000:
                raise ValueError("Credential requirement description is too long")
            value = item.get("value")
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError(f"Credential '{key}' needs a non-empty value")
            if isinstance(value, str) and len(value) > 64 * 1024:
                raise ValueError(f"Credential '{key}' value is too long")
            new_service = item.get("new_service")
            if new_service:
                service = CredentialServiceSvc().create_secret_service(
                    name=str(new_service.get("name") or key),
                    env_var_name=str(new_service.get("env_var_name") or key),
                    description=description,
                    owner=user if scope == SCOPE_PERSONAL else None,
                    organization_id=None if scope == SCOPE_PERSONAL else org_id,
                )
            else:
                try:
                    service_id = uuid.UUID(str(item.get("service_id") or ""))
                except ValueError:
                    raise ValueError(
                        f"Credential '{key}' needs service_id or new_service"
                    ) from None
                service = CredentialServiceSvc().get_service(
                    service_id, org_id=org_id, user=user
                )
            if scope == SCOPE_ORGANIZATION and service.owner_id is not None:
                raise ValueError(
                    "Organization plugins cannot use personal credential services"
                )
            if service.id in seen_services:
                raise ConflictError("Duplicate credential service in requirements")
            seen_services.add(service.id)
            credential = None
            if item.get("credential_id"):
                try:
                    credential_id = uuid.UUID(str(item["credential_id"]))
                except ValueError:
                    raise ValueError("credential_id must be a UUID") from None
                credential = credential_svc.get_visible_credential(
                    credential_id, user=user, org_id=org_id
                )
                if credential.service_id != service.id:
                    raise ValueError(
                        f"Credential '{credential.name}' does not belong to the "
                        f"credential service '{service.name}'"
                    )
                self._assert_credential_scope(credential, scope=scope, org_id=org_id)
            if value is not None and service.credential_type in {
                "mcp_oauth",
                "ssh_key",
            }:
                raise ValueError(
                    f"Credential '{key}' of type {service.credential_type} cannot "
                    "take a value here; connect or create it under Credentials"
                )
            prepared.append(
                {
                    "key": key,
                    "description": description,
                    "required": bool(item.get("required", True)),
                    "service": service,
                    "credential": credential,
                    "value": value,
                }
            )
        return prepared

    @staticmethod
    def _assert_credential_scope(credential, *, scope: str, org_id: uuid.UUID) -> None:
        """Organization plugins share organization credentials only."""
        if scope == SCOPE_ORGANIZATION and credential.organization_id != org_id:
            raise ValueError(
                "Organization plugins can only use organization credentials; "
                "personal credentials stay with their owner"
            )

    def store_values(
        self, plugin: Plugin, prepared: list[dict], *, org_id: uuid.UUID, user: Any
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
            value = item.get("value")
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

    def create(self, plugin: Plugin, prepared: list[dict]) -> None:
        """Persist the plugin's credential links."""
        self.requirements.bulk_create_for_plugin(plugin, prepared)

    def replace(self, plugin: Plugin, prepared: list[dict]) -> None:
        """Replace the plugin's credential links (services stay)."""
        self.requirements.delete_for_plugin(plugin.id)
        self.create(plugin, prepared)

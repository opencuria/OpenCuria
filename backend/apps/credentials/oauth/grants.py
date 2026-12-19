"""OAuth grant authorization policy over transaction-scoped repository operations."""

from __future__ import annotations

import uuid

from apps.credentials.models import (
    Credential,
    CredentialService,
    McpOAuthAuthorizationState,
    McpOAuthClientRegistration,
)
from apps.organizations.models import Membership
from apps.organizations.services.organizations import OrganizationService

from .metadata import registration_fingerprint, registration_metadata_safe
from .repositories import McpOAuthRepository, NewGrantValues


def membership_permits(
    state: McpOAuthAuthorizationState, membership: Membership | None
) -> bool:
    """Whether the member may still finish the authorization *state* started."""
    if membership is None:
        return False
    return not state.organization_credential or membership.role == "admin"


def registration_unchanged(
    state: McpOAuthAuthorizationState,
    service: CredentialService | None,
    registration: McpOAuthClientRegistration | None,
) -> bool:
    """Whether the service endpoint and client registration are unchanged.

    Both must still be the ones the authorization *state* started with.
    """
    if service is None or registration is None:
        return False
    if service.credential_type != "mcp_oauth":
        return False
    if service.oauth_server_url != state.server_url:
        return False
    return registration_metadata_safe(
        registration,
        expected_url=state.server_url,
        expected_issuer=state.issuer,
        expected_callback=state.redirect_uri,
    ) and (registration_fingerprint(registration) == state.registration_fingerprint)


class OAuthGrantService:
    """Recheck live authorization and finalize a new grant or explicit reconnect."""

    def __init__(
        self,
        *,
        repository: type[McpOAuthRepository] | None = None,
        organizations: OrganizationService | None = None,
    ) -> None:
        """Inject grant persistence and organization authorization boundaries."""
        self.repository = repository or McpOAuthRepository
        self.organizations = organizations or OrganizationService()

    @staticmethod
    def owner_matches_state(
        state: McpOAuthAuthorizationState, credential: Credential
    ) -> bool:
        """Return whether a reconnect target still belongs to the requested owner."""
        if state.organization_credential:
            return (
                credential.organization_id == state.organization_id
                and credential.user_id is None
            )
        return (
            credential.user_id == state.user_id and credential.organization_id is None
        )

    def reconnect_target_valid(
        self, state: McpOAuthAuthorizationState, target: Credential | None
    ) -> bool:
        """Whether *target* is still the credential the reconnect started for."""
        if target is None or target.service_id != state.service_id:
            return False
        if target.oauth_server_url != state.credential_server_url_snapshot:
            return False
        return self.owner_matches_state(
            state, target
        ) and self.repository.service_visible_to_org(
            target.service_id, state.organization_id
        )

    def persist(
        self, *, state: McpOAuthAuthorizationState, encrypted_value: str
    ) -> uuid.UUID:
        """Atomically recheck service, registration and owner before writing a grant."""
        with self.repository.grant_transaction():
            service = self.repository.get_service(state.service_id, lock=True)
            registration = self.repository.get_registration(
                state.registration_id, lock=True
            )
            membership = self.organizations.get_active_membership(
                state.user_id, state.organization_id, lock=True
            )
            if (
                service is None
                or registration is None
                or not membership_permits(state, membership)
                or not registration_unchanged(state, service, registration)
                or not self.repository.service_visible_to_org(
                    state.service_id, state.organization_id
                )
            ):
                raise ValueError("OAuth service, registration, or membership changed")
            if state.reconnect_existing:
                return self._reconnect(state, registration, encrypted_value)
            if not self.repository.service_active_for_org(
                state.service_id, state.organization_id, lock=True
            ):
                raise ValueError("OAuth service is inactive")
            return self.repository.create_grant(
                NewGrantValues(
                    user_id=None if state.organization_credential else state.user_id,
                    organization_id=(
                        state.organization_id if state.organization_credential else None
                    ),
                    service=service,
                    name=state.credential_name or f"{service.name} OAuth",
                    oauth_server_url=state.server_url,
                    oauth_resource=state.resource,
                    oauth_registration=registration,
                    encrypted_value=encrypted_value,
                    created_by_id=state.user_id,
                )
            ).id

    def _reconnect(
        self,
        state: McpOAuthAuthorizationState,
        registration: McpOAuthClientRegistration,
        encrypted_value: str,
    ) -> uuid.UUID:
        """Replace the grant of the locked reconnect target."""
        target = (
            self.repository.get_reconnect_target(state.credential_id, lock=True)
            if state.credential_id
            else None
        )
        if target is None or not self.reconnect_target_valid(state, target):
            raise ValueError("OAuth reconnect target was deleted or changed")
        self.repository.update_locked_grant(
            target,
            name=state.credential_name or target.name,
            oauth_server_url=state.server_url,
            oauth_resource=state.resource,
            oauth_registration=registration,
            oauth_status="connected",
            encrypted_value=encrypted_value,
        )
        return target.id

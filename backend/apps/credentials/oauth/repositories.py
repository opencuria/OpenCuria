"""Persistence of MCP OAuth client registrations, authorization states and grants."""

from __future__ import annotations

import hmac
import uuid
from contextlib import AbstractContextManager
from datetime import datetime
from typing import TypedDict, TypeVar, Unpack

from django.db import connection, models, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone
from pydantic import JsonValue

from apps.accounts.models import User
from apps.credentials.models import (
    Credential,
    CredentialService,
    McpOAuthAuthorizationState,
    McpOAuthClientRegistration,
    OrgCredentialServiceActivation,
)
from apps.credentials.repositories.credentials import CredentialServiceRepository
from apps.organizations.models import Organization

_M = TypeVar("_M", bound=models.Model)


class RegistrationValues(TypedDict):
    """A dynamic client registration of one MCP endpoint, callback and issuer."""

    server_url: str
    callback_url: str
    issuer: str
    client_id: str
    encrypted_client_secret: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str
    token_endpoint_auth_method: str
    scopes_supported: JsonValue


class AuthorizationStateValues(TypedDict):
    """A pending browser authorization; state and verifier stay hashed/encrypted."""

    state_hash: str
    browser_binding_hash: str
    encrypted_code_verifier: str
    user: User
    organization: Organization
    service: CredentialService
    credential: Credential | None
    credential_name: str
    credential_server_url_snapshot: str
    reconnect_existing: bool
    registration_fingerprint: str
    server_url: str
    resource: str
    issuer: str
    registration: McpOAuthClientRegistration
    organization_credential: bool
    redirect_uri: str
    scope: str
    expires_at: datetime


class NewGrantValues(TypedDict):
    """A new service-bound grant; exactly one of the owner ids is set."""

    user_id: int | None
    organization_id: uuid.UUID | None
    service: CredentialService
    name: str
    oauth_server_url: str
    oauth_resource: str
    oauth_registration: McpOAuthClientRegistration
    encrypted_value: str
    created_by_id: int


class GrantFields(TypedDict, total=False):
    """Credential columns a grant write may change; absent keys keep their value."""

    #: Credential name; absent: unchanged.
    name: str
    #: MCP server URL the grant belongs to; absent: unchanged.
    oauth_server_url: str
    #: Protected resource the token is bound to; absent: unchanged.
    oauth_resource: str
    #: Client registration at the authorization server; absent: unchanged.
    oauth_registration: McpOAuthClientRegistration
    #: Grant state (connected, ...); absent: unchanged.
    oauth_status: str
    #: Fernet-encrypted token set; absent: unchanged.
    encrypted_value: str


def _lock_queryset_self(query: QuerySet[_M]) -> QuerySet[_M]:
    """Lock only the queried row when joined nullable relations are present."""
    if connection.features.has_select_for_update_of:
        return query.select_for_update(of=("self",))
    return query.select_for_update()


class McpOAuthRepository:
    """Repository access for OAuth services, registration, state, and grants."""

    @staticmethod
    def grant_transaction() -> AbstractContextManager[None]:
        """Keep grant authorization reads, row locks and writes in one transaction."""
        return transaction.atomic()

    @staticmethod
    def get_service(
        service_id: uuid.UUID, *, lock: bool = False
    ) -> CredentialService | None:
        """Return a credential service, optionally locked for update."""
        query = CredentialService.objects.all()
        if lock:
            query = query.select_for_update()
        return query.filter(pk=service_id).first()

    @staticmethod
    def get_registration(
        registration_id: uuid.UUID, *, lock: bool = False
    ) -> McpOAuthClientRegistration | None:
        """Return a client registration, optionally locked for update."""
        query = McpOAuthClientRegistration.objects.all()
        if lock:
            query = query.select_for_update()
        return query.filter(pk=registration_id).first()

    @staticmethod
    def registration(
        server_url: str, callback_url: str, issuer: str
    ) -> McpOAuthClientRegistration | None:
        """Return the registration of one endpoint, callback and issuer."""
        return McpOAuthClientRegistration.objects.filter(
            server_url=server_url, callback_url=callback_url, issuer=issuer
        ).first()

    @staticmethod
    def save_registration(values: RegistrationValues) -> McpOAuthClientRegistration:
        """Store a registration unless one for its endpoint and issuer exists."""
        return McpOAuthClientRegistration.objects.get_or_create(
            server_url=values["server_url"],
            callback_url=values["callback_url"],
            issuer=values["issuer"],
            defaults=dict(values),
        )[0]

    @staticmethod
    def create_state(values: AuthorizationStateValues) -> McpOAuthAuthorizationState:
        """Store a pending authorization state."""
        return McpOAuthAuthorizationState.objects.create(**values)

    @staticmethod
    def purge_finished_states(*, now: datetime) -> int:
        """Delete consumed and expired authorization states; return the count."""
        return McpOAuthAuthorizationState.objects.filter(
            Q(consumed_at__isnull=False) | Q(expires_at__lte=now)
        ).delete()[0]

    @staticmethod
    def consume_state(
        *, state_hash: str, now: datetime
    ) -> McpOAuthAuthorizationState | None:
        """Lock a pending, unexpired state with its relations, if any."""
        return (
            _lock_queryset_self(McpOAuthAuthorizationState.objects.all())
            .select_related(
                "user", "organization", "service", "registration", "credential"
            )
            .filter(state_hash=state_hash, consumed_at__isnull=True, expires_at__gt=now)
            .first()
        )

    @staticmethod
    def mark_state_consumed(
        state: McpOAuthAuthorizationState, consumed_at: datetime
    ) -> None:
        """Record that *state* was used, so it never authorizes again."""
        state.consumed_at = consumed_at
        state.save(update_fields=["consumed_at"])

    @staticmethod
    def consume_state_and_match_binding(
        *, state_hash: str, binding_hash: str, now: datetime
    ) -> tuple[McpOAuthAuthorizationState | None, bool]:
        """Consume once and compare only the supplied browser cookie hash."""
        with transaction.atomic():
            state = McpOAuthRepository.consume_state(state_hash=state_hash, now=now)
            if state is None:
                return None, False
            matched = hmac.compare_digest(state.browser_binding_hash, binding_hash)
            McpOAuthRepository.mark_state_consumed(state, now)
        return state, matched

    @staticmethod
    def service_visible_to_org(service_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        """Whether the service is global or belongs to the organization."""
        return (
            CredentialServiceRepository.list_visible_to_org(org_id)
            .filter(id=service_id)
            .exists()
        )

    @staticmethod
    def service_active_for_org(
        service_id: uuid.UUID, org_id: uuid.UUID, *, lock: bool = False
    ) -> bool:
        """Whether the organization activated the service (optionally locked)."""
        query = OrgCredentialServiceActivation.objects.filter(
            credential_service_id=service_id, organization_id=org_id
        )
        if lock:
            query = query.select_for_update()
        return query.exists()

    @staticmethod
    def get_credential(
        credential_id: uuid.UUID, *, lock: bool = False
    ) -> Credential | None:
        """Return an MCP OAuth credential with its relations, optionally locked."""
        query = Credential.objects.select_related(
            "service", "oauth_registration", "user", "organization"
        )
        if lock:
            query = _lock_queryset_self(query)
        return query.filter(
            pk=credential_id, service__credential_type="mcp_oauth"
        ).first()

    @staticmethod
    def get_reconnect_target(
        credential_id: uuid.UUID, *, lock: bool = False
    ) -> Credential | None:
        """Return any credential with its relations; callers check the type."""
        query = Credential.objects.select_related(
            "service", "oauth_registration", "user", "organization"
        )
        if lock:
            query = _lock_queryset_self(query)
        return query.filter(pk=credential_id).first()

    @staticmethod
    def create_grant(values: NewGrantValues) -> Credential:
        """Insert a service-bound grant without resolving owner relationships."""
        return Credential.objects.create(**values, oauth_status="connected")

    @staticmethod
    def update_locked_grant(
        credential: Credential, **values: Unpack[GrantFields]
    ) -> None:
        """Write grant columns of a credential the caller holds locked."""
        for key, value in values.items():
            setattr(credential, key, value)
        credential.save(update_fields=[*values, "updated_at"])

    @staticmethod
    def replace_grant(
        credential_id: uuid.UUID, *, expected: str, **values: Unpack[GrantFields]
    ) -> bool:
        """Compare-and-swap a connected grant; False if it changed meanwhile."""
        return bool(
            Credential.objects.filter(
                pk=credential_id,
                service__credential_type="mcp_oauth",
                oauth_status="connected",
                encrypted_value=expected,
            ).update(**values, updated_at=timezone.now())
        )

    @staticmethod
    def update_oauth(credential_id: uuid.UUID, **values: Unpack[GrantFields]) -> int:
        """Write grant columns of an MCP OAuth credential; return the row count."""
        return Credential.objects.filter(
            pk=credential_id, service__credential_type="mcp_oauth"
        ).update(**values)

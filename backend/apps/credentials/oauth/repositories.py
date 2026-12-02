"""Persistence of MCP OAuth client registrations, authorization states and grants."""

from __future__ import annotations

import hmac
import uuid
from contextlib import AbstractContextManager

from django.db import connection, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.credentials.models import (
    Credential,
    CredentialService,
    McpOAuthAuthorizationState,
    McpOAuthClientRegistration,
    OrgCredentialServiceActivation,
)
from apps.credentials.repositories.credentials import CredentialServiceRepository


def _lock_queryset_self(query: QuerySet) -> QuerySet:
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
    def get_service(service_id: uuid.UUID, *, lock: bool = False):
        query = CredentialService.objects.all()
        if lock:
            query = query.select_for_update()
        return query.filter(pk=service_id).first()

    @staticmethod
    def get_registration(registration_id: uuid.UUID, *, lock: bool = False):
        query = McpOAuthClientRegistration.objects.all()
        if lock:
            query = query.select_for_update()
        return query.filter(pk=registration_id).first()

    @staticmethod
    def registration(server_url: str, callback_url: str, issuer: str):
        return McpOAuthClientRegistration.objects.filter(
            server_url=server_url, callback_url=callback_url, issuer=issuer
        ).first()

    @staticmethod
    def save_registration(**values):
        return McpOAuthClientRegistration.objects.get_or_create(
            server_url=values["server_url"],
            callback_url=values["callback_url"],
            issuer=values["issuer"],
            defaults=values,
        )[0]

    @staticmethod
    def create_state(**values):
        return McpOAuthAuthorizationState.objects.create(**values)

    @staticmethod
    def purge_finished_states(*, now) -> int:
        """Delete consumed and expired authorization states; return the count."""
        return McpOAuthAuthorizationState.objects.filter(
            Q(consumed_at__isnull=False) | Q(expires_at__lte=now)
        ).delete()[0]

    @staticmethod
    def consume_state(*, state_hash: str, now):
        return (
            _lock_queryset_self(McpOAuthAuthorizationState.objects.all())
            .select_related(
                "user", "organization", "service", "registration", "credential"
            )
            .filter(state_hash=state_hash, consumed_at__isnull=True, expires_at__gt=now)
            .first()
        )

    @staticmethod
    def mark_state_consumed(state: McpOAuthAuthorizationState, consumed_at) -> None:
        state.consumed_at = consumed_at
        state.save(update_fields=["consumed_at"])

    @staticmethod
    def consume_state_and_match_binding(*, state_hash: str, binding_hash: str, now):
        """Consume once and compare only the supplied browser cookie hash."""
        state = None
        matched = False
        with transaction.atomic():
            state = McpOAuthRepository.consume_state(state_hash=state_hash, now=now)
            if state is None:
                return None, False
            matched = hmac.compare_digest(state.browser_binding_hash, binding_hash)
            McpOAuthRepository.mark_state_consumed(state, now)
        return state, matched

    @staticmethod
    def service_visible_to_org(service_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        return (
            CredentialServiceRepository.list_visible_to_org(org_id)
            .filter(id=service_id)
            .exists()
        )

    @staticmethod
    def service_active_for_org(
        service_id: uuid.UUID, org_id: uuid.UUID, *, lock: bool = False
    ) -> bool:
        query = OrgCredentialServiceActivation.objects.filter(
            credential_service_id=service_id, organization_id=org_id
        )
        if lock:
            query = query.select_for_update()
        return query.exists()

    @staticmethod
    def get_credential(credential_id: uuid.UUID, *, lock: bool = False):
        query = Credential.objects.select_related(
            "service", "oauth_registration", "user", "organization"
        )
        if lock:
            query = _lock_queryset_self(query)
        return query.filter(
            pk=credential_id, service__credential_type="mcp_oauth"
        ).first()

    @staticmethod
    def get_reconnect_target(credential_id: uuid.UUID, *, lock: bool = False):
        query = Credential.objects.select_related(
            "service", "oauth_registration", "user", "organization"
        )
        if lock:
            query = _lock_queryset_self(query)
        return query.filter(pk=credential_id).first()

    @staticmethod
    def create_grant(
        *,
        user_id: int | None,
        organization_id: uuid.UUID | None,
        service: CredentialService,
        name: str,
        server_url: str,
        resource: str,
        registration: McpOAuthClientRegistration,
        encrypted_value: str,
        created_by_id: int,
    ) -> Credential:
        """Insert a service-bound grant without resolving owner relationships."""
        return Credential.objects.create(
            user_id=user_id,
            organization_id=organization_id,
            service=service,
            name=name,
            encrypted_value=encrypted_value,
            created_by_id=created_by_id,
            oauth_server_url=server_url,
            oauth_resource=resource,
            oauth_registration=registration,
            oauth_status="connected",
        )

    @staticmethod
    def update_locked_grant(credential: Credential, **values) -> None:
        for key, value in values.items():
            setattr(credential, key, value)
        credential.save(update_fields=[*values, "updated_at"])

    @staticmethod
    def replace_grant(credential_id: uuid.UUID, *, expected: str, **values) -> bool:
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
    def update_oauth(credential_id: uuid.UUID, **values) -> int:
        return Credential.objects.filter(
            pk=credential_id, service__credential_type="mcp_oauth"
        ).update(**values)

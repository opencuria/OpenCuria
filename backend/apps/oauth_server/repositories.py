"""Persistence of clients, authorization requests, codes, grants and tokens."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from django.db.models import Q

from apps.accounts.models import User

from .models import (
    AuthorizationCode,
    AuthorizationRequest,
    ClientKind,
    OAuthClient,
    OAuthGrant,
    OAuthToken,
)


@dataclass(frozen=True)
class ClientRecord:
    """What a client declares: its ID, name and redirect URIs."""

    client_id: str
    name: str
    redirect_uris: list[str]


@dataclass(frozen=True)
class Authorization:
    """What the user authorizes a client to do, and where it is sent back."""

    client: OAuthClient
    redirect_uri: str
    code_challenge: str
    scope: str
    resource: str


class ClientRepository:
    """OAuth clients."""

    @staticmethod
    def get(client_id: str) -> OAuthClient | None:
        """Return the client with this OAuth ``client_id``."""
        return OAuthClient.objects.filter(client_id=client_id).first()

    @staticmethod
    def save_document(record: ClientRecord, expires_at: datetime) -> OAuthClient:
        """Store a client's fetched metadata document until *expires_at*."""
        client, _created = OAuthClient.objects.update_or_create(
            client_id=record.client_id,
            defaults={
                "kind": ClientKind.METADATA_DOCUMENT,
                "name": record.name,
                "redirect_uris": record.redirect_uris,
                "metadata_expires_at": expires_at,
            },
        )
        return client

    @staticmethod
    def create_registered(record: ClientRecord) -> OAuthClient:
        """Store a dynamically registered client."""
        return OAuthClient.objects.create(
            client_id=record.client_id,
            kind=ClientKind.REGISTERED,
            name=record.name,
            redirect_uris=record.redirect_uris,
        )

    @staticmethod
    def delete_unused_registered(created_before: datetime) -> None:
        """Delete registered clients that never got a grant since registering."""
        OAuthClient.objects.filter(
            kind=ClientKind.REGISTERED,
            created_at__lt=created_before,
            grants__isnull=True,
        ).delete()


class AuthorizationRepository:
    """Pending authorization requests and authorization codes."""

    @staticmethod
    def create_request(
        authorization: Authorization, *, state: str, expires_at: datetime
    ) -> AuthorizationRequest:
        """Store a checked request until the user decides or it expires."""
        return AuthorizationRequest.objects.create(
            client=authorization.client,
            redirect_uri=authorization.redirect_uri,
            state=state,
            code_challenge=authorization.code_challenge,
            scope=authorization.scope,
            resource=authorization.resource,
            expires_at=expires_at,
        )

    @staticmethod
    def get_live_request(
        request_id: uuid.UUID, now: datetime
    ) -> AuthorizationRequest | None:
        """Return an unexpired request with its client."""
        return (
            AuthorizationRequest.objects.select_related("client")
            .filter(id=request_id, expires_at__gt=now)
            .first()
        )

    @staticmethod
    def delete_request(request: AuthorizationRequest) -> bool:
        """Delete a decided request; False when another decision came first."""
        deleted, _rows = AuthorizationRequest.objects.filter(id=request.id).delete()
        return deleted > 0

    @staticmethod
    def create_code(
        authorization: Authorization,
        *,
        user: User,
        code_hash: str,
        expires_at: datetime,
    ) -> AuthorizationCode:
        """Store the hash of a new authorization code."""
        return AuthorizationCode.objects.create(
            code_hash=code_hash,
            user=user,
            client=authorization.client,
            redirect_uri=authorization.redirect_uri,
            code_challenge=authorization.code_challenge,
            scope=authorization.scope,
            resource=authorization.resource,
            expires_at=expires_at,
        )

    @staticmethod
    def lock_code(code_hash: str) -> AuthorizationCode | None:
        """Return the code for *code_hash*, row-locked inside a transaction."""
        return (
            AuthorizationCode.objects.select_for_update()
            .select_related("client", "user")
            .filter(code_hash=code_hash)
            .first()
        )

    @staticmethod
    def mark_code_used(
        code: AuthorizationCode, grant: OAuthGrant, at: datetime
    ) -> None:
        """Record that *code* was exchanged for *grant*."""
        code.used_at = at
        code.grant = grant
        code.save(update_fields=["used_at", "grant"])

    @staticmethod
    def delete_expired(now: datetime) -> None:
        """Delete expired requests and codes."""
        AuthorizationRequest.objects.filter(expires_at__lte=now).delete()
        AuthorizationCode.objects.filter(expires_at__lte=now).delete()


class GrantRepository:
    """Grants: the apps users connected."""

    @staticmethod
    def create(authorization: Authorization, user: User) -> OAuthGrant:
        """Store a new grant of *user* to the authorization's client."""
        return OAuthGrant.objects.create(
            user=user,
            client=authorization.client,
            scope=authorization.scope,
            resource=authorization.resource,
        )

    @staticmethod
    def list_active(user: User) -> list[OAuthGrant]:
        """Return the user's unrevoked grants with their clients, newest first."""
        return list(
            OAuthGrant.objects.select_related("client").filter(
                user=user, revoked_at__isnull=True
            )
        )

    @staticmethod
    def get_active(grant_id: uuid.UUID, user: User) -> OAuthGrant | None:
        """Return one of the user's unrevoked grants."""
        return OAuthGrant.objects.filter(
            id=grant_id, user=user, revoked_at__isnull=True
        ).first()

    @staticmethod
    def revoke(grant_id: uuid.UUID, at: datetime) -> None:
        """Revoke a grant (and so all of its tokens) unless it already is."""
        OAuthGrant.objects.filter(id=grant_id, revoked_at__isnull=True).update(
            revoked_at=at
        )

    @staticmethod
    def revoke_all(user: User, at: datetime) -> None:
        """Revoke every grant of *user*."""
        OAuthGrant.objects.filter(user=user, revoked_at__isnull=True).update(
            revoked_at=at
        )

    @staticmethod
    def touch(grant: OAuthGrant, at: datetime) -> None:
        """Record that the grant's app used it."""
        OAuthGrant.objects.filter(id=grant.id).update(last_used_at=at)
        grant.last_used_at = at

    @staticmethod
    def delete_revoked(revoked_before: datetime) -> None:
        """Delete grants revoked before *revoked_before*, with their tokens."""
        OAuthGrant.objects.filter(revoked_at__lt=revoked_before).delete()


class TokenRepository:
    """Access and refresh tokens."""

    @staticmethod
    def create(
        grant: OAuthGrant, kind: str, token_hash: str, expires_at: datetime
    ) -> None:
        """Store the hash of a new token of *grant*."""
        OAuthToken.objects.create(
            grant=grant, kind=kind, token_hash=token_hash, expires_at=expires_at
        )

    @staticmethod
    def get(token_hash: str) -> OAuthToken | None:
        """Return the token for *token_hash* with its grant, client and user."""
        return (
            OAuthToken.objects.select_related("grant__client", "grant__user")
            .filter(token_hash=token_hash)
            .first()
        )

    @staticmethod
    def lock(token_hash: str) -> OAuthToken | None:
        """Return the token for *token_hash*, row-locked inside a transaction."""
        return (
            OAuthToken.objects.select_for_update()
            .select_related("grant__client", "grant__user")
            .filter(token_hash=token_hash)
            .first()
        )

    @staticmethod
    def mark_rotated(token: OAuthToken, at: datetime) -> None:
        """Record that a refresh token was replaced by a newer one."""
        token.rotated_at = at
        token.save(update_fields=["rotated_at"])

    @staticmethod
    def delete_expired(now: datetime) -> None:
        """Delete expired tokens (an expired refresh token is dead anyway)."""
        OAuthToken.objects.filter(Q(expires_at__lte=now)).delete()

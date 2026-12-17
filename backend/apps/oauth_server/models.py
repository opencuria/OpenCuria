"""Clients, authorizations and tokens of the authorization server.

Secrets (authorization codes, access and refresh tokens) are stored as
SHA-256 hashes only; the raw values leave the server exactly once.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from django.conf import settings
from django.db import models

from apps.accounts.models import User
from common.models import (
    blank_char,
    creation_timestamp,
    optional_timestamp,
    uuid_primary_key,
)


class ClientKind(models.TextChoices):
    """How a client identified itself."""

    #: Its ``client_id`` is the HTTPS URL of a Client ID Metadata Document.
    METADATA_DOCUMENT = "metadata_document", "Client ID Metadata Document"
    #: It registered dynamically (RFC 7591) and got a ``client_id``.
    REGISTERED = "registered", "Dynamic registration"


class TokenKind(models.TextChoices):
    """What a token is good for."""

    ACCESS = "access", "Access token"
    REFRESH = "refresh", "Refresh token"


def _uri() -> models.CharField[str, str]:
    return models.CharField(max_length=2048)


class OAuthClient(models.Model):
    """An app that signs users in: public clients only (no secret)."""

    id = uuid_primary_key()
    client_id: models.CharField[str, str] = models.CharField(
        max_length=2048, unique=True
    )
    kind: models.CharField[str, str] = models.CharField(
        max_length=32, choices=ClientKind.choices
    )
    #: The app's self-asserted name (``client_name``).
    name: models.CharField[str, str] = models.CharField(max_length=255)
    redirect_uris: models.JSONField[list[str], list[str]] = models.JSONField(
        default=list
    )
    created_at = creation_timestamp()
    #: Metadata documents are fetched again after this moment.
    metadata_expires_at = optional_timestamp()

    class Meta:
        db_table = "oauth_server_client"
        verbose_name = "OAuth client"
        verbose_name_plural = "OAuth clients"

    def __str__(self) -> str:
        return f"{self.name} ({self.client_id})"


class _Authorization(models.Model):
    """What a client asks for: its client, redirect, PKCE challenge and scope."""

    id = uuid_primary_key()
    client: models.ForeignKey[OAuthClient] = models.ForeignKey(
        OAuthClient, on_delete=models.CASCADE, related_name="+"
    )
    #: The client row's primary key (not its OAuth ``client_id``).
    client_id: uuid.UUID
    redirect_uri = _uri()
    code_challenge: models.CharField[str, str] = models.CharField(max_length=128)
    scope: models.CharField[str, str] = models.CharField(max_length=255)
    resource = _uri()
    created_at = creation_timestamp()
    expires_at: models.DateTimeField[datetime, datetime] = models.DateTimeField()

    class Meta:
        abstract = True

    def __str__(self) -> str:
        return f"{self.client} ({self.id})"


class AuthorizationRequest(_Authorization):
    """A client's checked authorization request, waiting for the user's decision."""

    #: The client's opaque ``state``, returned with the redirect.
    state = blank_char(2048)

    class Meta(_Authorization.Meta):
        db_table = "oauth_server_authorizationrequest"
        verbose_name = "authorization request"
        verbose_name_plural = "authorization requests"


class OAuthGrant(models.Model):
    """One app a user connected: the authorization its tokens belong to.

    Revoking it ends every token at once.
    """

    id = uuid_primary_key()
    user: models.ForeignKey[User] = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="oauth_grants"
    )
    user_id: int
    client: models.ForeignKey[OAuthClient] = models.ForeignKey(
        OAuthClient, on_delete=models.CASCADE, related_name="grants"
    )
    #: The client row's primary key (not its OAuth ``client_id``).
    client_id: uuid.UUID
    scope: models.CharField[str, str] = models.CharField(max_length=255)
    resource = _uri()
    created_at = creation_timestamp()
    last_used_at = optional_timestamp()
    revoked_at = optional_timestamp()

    class Meta:
        db_table = "oauth_server_grant"
        verbose_name = "OAuth grant"
        verbose_name_plural = "OAuth grants"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.user} → {self.client.name}"


class AuthorizationCode(_Authorization):
    """A single-use code for one approved authorization request."""

    code_hash: models.CharField[str, str] = models.CharField(max_length=64, unique=True)
    user: models.ForeignKey[User] = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    user_id: int
    used_at = optional_timestamp()
    #: The grant its exchange created; using the code again revokes it.
    grant: models.ForeignKey[OAuthGrant | None] = models.ForeignKey(
        OAuthGrant, on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    grant_id: uuid.UUID | None

    class Meta(_Authorization.Meta):
        db_table = "oauth_server_authorizationcode"
        verbose_name = "authorization code"
        verbose_name_plural = "authorization codes"


class OAuthToken(models.Model):
    """An access or refresh token of a grant.

    Refreshing rotates the refresh token: the used one gets ``rotated_at``,
    and presenting it again revokes the grant.
    """

    id = uuid_primary_key()
    grant: models.ForeignKey[OAuthGrant] = models.ForeignKey(
        OAuthGrant, on_delete=models.CASCADE, related_name="tokens"
    )
    grant_id: uuid.UUID
    kind: models.CharField[str, str] = models.CharField(
        max_length=16, choices=TokenKind.choices
    )
    token_hash: models.CharField[str, str] = models.CharField(
        max_length=64, unique=True
    )
    created_at = creation_timestamp()
    expires_at: models.DateTimeField[datetime, datetime] = models.DateTimeField()
    rotated_at = optional_timestamp()

    class Meta:
        db_table = "oauth_server_token"
        verbose_name = "OAuth token"
        verbose_name_plural = "OAuth tokens"
        indexes = [
            models.Index(fields=["expires_at"], name="oauth_token_expiry"),
        ]

    def __str__(self) -> str:
        return f"{self.kind} of {self.grant_id}"

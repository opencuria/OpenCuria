"""Connected apps: the grants a user gave, listed and revoked by the user."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from django.utils import timezone

from apps.accounts.models import User
from apps.oauth_server.models import ClientKind
from apps.oauth_server.repositories import GrantRepository
from common.exceptions import NotFoundError


@dataclass(frozen=True)
class ConnectedApp:
    """One app with access to the user's account."""

    id: uuid.UUID
    name: str
    #: The host of a metadata document's URL; None for registered clients.
    host: str | None
    created_at: datetime
    last_used_at: datetime | None


class ConnectedAppService:
    """List and revoke the user's grants."""

    def __init__(self) -> None:
        self.grants = GrantRepository

    def list(self, user: User) -> list[ConnectedApp]:
        """Return the apps with access to *user*'s account, newest first."""
        return [
            ConnectedApp(
                id=grant.id,
                name=grant.client.name,
                host=urlsplit(grant.client.client_id).hostname
                if grant.client.kind == ClientKind.METADATA_DOCUMENT.value
                else None,
                created_at=grant.created_at,
                last_used_at=grant.last_used_at,
            )
            for grant in self.grants.list_active(user)
        ]

    def revoke(self, user: User, grant_id: uuid.UUID) -> None:
        """End an app's access at once: all of its tokens stop working.

        Raises:
            NotFoundError: When the grant is not the user's or already revoked.
        """
        grant = self.grants.get_active(grant_id, user)
        if grant is None:
            raise NotFoundError("Connected app")
        self.grants.revoke(grant.id, timezone.now())

    def revoke_all(self, user: User) -> None:
        """End the access of every app the user connected."""
        self.grants.revoke_all(user, timezone.now())

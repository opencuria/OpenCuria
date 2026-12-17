"""Delete what the authorization server no longer needs.

Runs with each new authorization and registration, so no worker is needed:
expired requests, codes and tokens, registered clients that never got a
grant within a day, and grants revoked a month ago.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from apps.oauth_server.repositories import (
    AuthorizationRepository,
    ClientRepository,
    GrantRepository,
    TokenRepository,
)

#: A registered client that got no grant within this time is deleted.
UNUSED_CLIENT_AGE = timedelta(days=1)
#: Revoked grants stay this long (their tokens are dead already).
REVOKED_GRANT_AGE = timedelta(days=30)


def purge(now: datetime) -> None:
    """Delete expired and unused records as of *now*."""
    AuthorizationRepository.delete_expired(now)
    TokenRepository.delete_expired(now)
    ClientRepository.delete_unused_registered(now - UNUSED_CLIENT_AGE)
    GrantRepository.delete_revoked(now - REVOKED_GRANT_AGE)

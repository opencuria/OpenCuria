"""Test factory for accounts keyed by email, as sign-up and SSO create them."""

from __future__ import annotations

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import User
from apps.accounts.services.sessions import session_ref
from common.tickets import EntryGrant


def create_user(
    email: str,
    password: str | None = None,
    *,
    username: str | None = None,
    **fields: object,
) -> User:
    """Create a user whose username defaults to its email."""
    return User.objects.create_user(
        username=username or email, email=email, password=password, **fields
    )


def login_grant(user: User, user_agent: str = "") -> EntryGrant:
    """Sign *user* in and return the entry grant of the new login session."""
    backend = DjangoJWTBackend()
    tokens = backend.generate_tokens(user, user_agent)
    session_id = backend.validate_access_token(tokens.access_token).session_id
    return EntryGrant(user_id=user.id, session=session_ref(session_id))

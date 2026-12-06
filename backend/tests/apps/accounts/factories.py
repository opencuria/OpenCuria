"""Test factory for accounts keyed by email, as sign-up and SSO create them."""

from __future__ import annotations

from apps.accounts.models import User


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

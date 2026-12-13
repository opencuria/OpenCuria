"""Deployment administrators: the admin a fresh deployment starts with."""

from __future__ import annotations

from apps.accounts.models import User
from apps.accounts.repositories import UserRepository


def admin_exists(email: str) -> bool:
    """Whether a user with exactly *email* exists."""
    return UserRepository.get_by_email(email) is not None


def ensure_admin(email: str, password: str) -> User:
    """Make the user with *email* a staff superuser, creating it with *password*.

    An existing user keeps its password unless *password* is not empty.
    """
    return UserRepository.ensure_superuser(email, password)

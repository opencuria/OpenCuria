"""Deployment administrators: the admin a fresh deployment starts with.

Instance admins are the active superusers, who also administer Django admin.
They manage what belongs to the instance instead of one organization, such as
instance runners.
"""

from __future__ import annotations

from apps.accounts.models import User
from apps.accounts.repositories import UserRepository
from common.exceptions import AuthenticationError


def admin_exists(email: str) -> bool:
    """Whether a user with exactly *email* exists."""
    return UserRepository.get_by_email(email) is not None


def ensure_admin(email: str, password: str) -> User:
    """Make the user with *email* a staff superuser, creating it with *password*.

    An existing user keeps its password unless *password* is not empty.
    """
    return UserRepository.ensure_superuser(email, password)


def list_instance_admins() -> list[User]:
    """Return everybody who administers the instance."""
    return UserRepository.list_active_superusers()


def is_instance_admin(user: User) -> bool:
    """Whether *user* administers the instance (an active superuser)."""
    return bool(user.is_active and user.is_superuser)


def require_instance_admin(user: User) -> None:
    """Raise ``AuthenticationError`` unless *user* administers the instance."""
    if not is_instance_admin(user):
        raise AuthenticationError("You must be an instance admin")

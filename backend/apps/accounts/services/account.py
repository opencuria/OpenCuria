"""Accounts: creating one, and the signed-in user's own name and password.

The email address is the login and stays fixed. SSO accounts may have no
local password; they sign in through their identity provider only.
"""

from __future__ import annotations

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.accounts.models import User
from apps.accounts.repositories import UserRepository
from apps.accounts.services.sessions import LoginSessionService
from common.exceptions import ConflictError, InvalidRequestError

#: Length of ``first_name`` and ``last_name`` in Django's user model.
NAME_MAX_LENGTH = 150


def has_password(user: User) -> bool:
    """Whether *user* can sign in with a local password."""
    return bool(user.password) and user.has_usable_password()


def _clean_name(given: str) -> str:
    """Return *given* without surrounding spaces.

    Raises:
        InvalidRequestError: The name is longer than Django allows.
    """
    name = given.strip()
    if len(name) > NAME_MAX_LENGTH:
        raise InvalidRequestError(
            f"Names are at most {NAME_MAX_LENGTH} characters long."
        )
    return name


def _check_password(password: str, user: User) -> None:
    """Raise ``InvalidRequestError`` when *password* breaks the password rules."""
    try:
        validate_password(password, user)
    except ValidationError as exc:
        raise InvalidRequestError(" ".join(exc.messages)) from None


class AccountService:
    """Create accounts; change the name and password of one's own account."""

    def create_account(
        self, *, email: str, password: str, first_name: str, last_name: str
    ) -> User:
        """Create an active account that signs in with *password*.

        Raises:
            ConflictError: An account with *email* exists (in any letter case).
            InvalidRequestError: A name is too long or the password breaks the
                password rules.
        """
        profile = {
            "first_name": _clean_name(first_name),
            "last_name": _clean_name(last_name),
        }
        _check_password(password, User(email=email, **profile))
        if self.account_exists(email):
            raise _account_exists()
        try:
            with transaction.atomic():
                return UserRepository.create_with_password(email, password, **profile)
        except IntegrityError:
            raise _account_exists() from None

    def update_profile(
        self, user: User, *, first_name: str | None, last_name: str | None
    ) -> User:
        """Set the given names; ``None`` keeps a name, surrounding spaces go.

        Raises:
            InvalidRequestError: A name is longer than Django allows.
        """
        changes: dict[str, str] = {}
        for field, given in (("first_name", first_name), ("last_name", last_name)):
            if given is None:
                continue
            name = _clean_name(given)
            if getattr(user, field) != name:
                changes[field] = name
        return UserRepository.update_profile(user, **changes)

    @staticmethod
    def account_exists(email: str) -> bool:
        """Whether an account has *email*, in any letter case."""
        return UserRepository.find_by_email(email) is not None

    @staticmethod
    def require_password(user: User) -> None:
        """Raise ``ConflictError`` unless *user* has a local password to change."""
        if not has_password(user):
            raise ConflictError(
                "This account signs in with single sign-on and has no password.",
                code="password_unavailable",
            )

    def change_password(self, user: User, new_password: str) -> None:
        """Set a new password and end every session of *user* on every device.

        The caller has verified the current password.

        Raises:
            ConflictError: The account has no local password (SSO only).
            InvalidRequestError: The password breaks the password rules.
        """
        self.require_password(user)
        _check_password(new_password, user)
        with transaction.atomic():
            UserRepository.set_password(user, new_password)
            LoginSessionService().end_all(user)


def _account_exists() -> ConflictError:
    return ConflictError(
        "An account with this email exists. Sign in instead.", code="account_exists"
    )

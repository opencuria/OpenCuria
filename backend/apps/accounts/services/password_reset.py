"""Password resets: a signed link that sets a new password once.

Users who forgot their password get the link by email (only on instances
that send email); organization admins can hand a member one to copy
(``apps.organizations``). Setting the password ends the link, every other
link of the account and every session on every device.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.core import signing
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from apps.accounts.models import User
from apps.accounts.repositories import UserRepository
from apps.accounts.services.account import AccountService, has_password
from common.exceptions import LinkInvalidError
from common.mail import ActionEmail, EmailNotSentError, email_enabled, send_email_later

#: How long an emailed link works: only its recipient can use it, at once.
EMAIL_LINK_LIFETIME = timedelta(hours=1)
#: How long a link an admin copied works: it travels through other channels.
ADMIN_LINK_LIFETIME = timedelta(days=1)

_SALT = "opencuria.accounts.password-reset"


@dataclass(frozen=True)
class ResetLink:
    """A password reset link and when it stops working."""

    url: str
    expires_at: datetime


def _state(user: User) -> str:
    """Fingerprint of what a link must still match: password, email, status.

    A new password (the link's own use included) or email ends every link.
    """
    value = f"{user.pk}|{user.password}|{user.email}|{user.is_active}"
    return salted_hmac(_SALT, value, algorithm="sha256").hexdigest()[:32]


class PasswordResetService:
    """Issue password reset links and set passwords through them."""

    def link(self, user: User, lifetime: timedelta) -> ResetLink:
        """Return a reset link for *user* that works for *lifetime*.

        Raises:
            ConflictError: The account has no local password (SSO only).
        """
        AccountService.require_password(user)
        expires_at = timezone.now() + lifetime
        token = signing.dumps(
            [user.pk, int(expires_at.timestamp()), _state(user)], salt=_SALT
        )
        return ResetLink(
            url=f"{settings.PUBLIC_URL}/reset-password/{token}", expires_at=expires_at
        )

    def request_by_email(self, email: str) -> None:
        """Email a link when *email* names an active account with a password.

        Unknown, disabled and SSO-only accounts get nothing; the caller's answer
        and its timing are the same either way (the mail goes out later).

        Raises:
            EmailNotSentError: This instance sends no email.
        """
        if not email_enabled():
            raise EmailNotSentError("This instance does not send email.")
        user = UserRepository.get_by_email(email.strip())
        if user is None or not user.is_active or not has_password(user):
            return
        link = self.link(user, EMAIL_LINK_LIFETIME)
        send_email_later(
            ActionEmail(
                kind="password_reset",
                to=user.email,
                subject="Reset your OpenCuria password",
                paragraphs=(
                    (
                        "Someone asked to reset the password of the OpenCuria "
                        f"account {user.email}."
                    ),
                    (
                        "Choose a new password with the link below. It works "
                        "once, for one hour, and signs you out on every device."
                    ),
                ),
                action_label="Reset password",
                action_url=link.url,
                footer=(
                    (
                        "If you did not ask for this, ignore this email: your "
                        "password stays unchanged."
                    ),
                ),
            )
        )

    def user_of(self, token: str) -> User:
        """Return the active user a still-valid *token* resets.

        Raises:
            LinkInvalidError: The token is forged, used up or expired.
        """
        try:
            payload: object = signing.loads(token, salt=_SALT)
        except signing.BadSignature:
            raise LinkInvalidError from None
        match payload:
            case [int(user_id), int(expires), str(state)]:
                pass
            case _:
                raise LinkInvalidError
        if expires <= timezone.now().timestamp():
            raise LinkInvalidError
        user = UserRepository.get_by_id(user_id)
        if (
            user is None
            or not user.is_active
            or not constant_time_compare(state, _state(user))
        ):
            raise LinkInvalidError
        return user

    def reset(self, token: str, new_password: str) -> User:
        """Set *new_password* through *token*, ending it and every session.

        Raises:
            LinkInvalidError: The token is forged, used up or expired.
            ConflictError: The account has no local password (SSO only).
            InvalidRequestError: The password breaks the password rules.
        """
        user = self.user_of(token)
        AccountService().change_password(user, new_password)
        return user

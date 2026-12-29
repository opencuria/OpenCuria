"""Password logins to Django's admin (``AUTHENTICATION_BACKENDS``)."""

from __future__ import annotations

from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.base_user import AbstractBaseUser
from django.http import HttpRequest
from typing_extensions import override

from common.exceptions import TooManyAttemptsError

from .auth_backends import FailedLogins

# Django loads the backend by its dotted path (settings).
__all__ = ["AdminLoginBackend"]


class AdminLoginBackend(ModelBackend):
    """Checks passwords under the same limit as the web app's login."""

    @override
    def authenticate(
        self,
        request: HttpRequest | None,
        username: str | None = None,
        password: str | None = None,
        **kwargs: object,
    ) -> AbstractBaseUser | None:
        """Return the user of a correct password; None while the email is locked."""
        if username is None or password is None:
            return None
        failed_logins = FailedLogins()
        try:
            failed_logins.require_allowed(username)
        except TooManyAttemptsError:
            return None
        user = super().authenticate(request, username, password)
        if user is None:
            failed_logins.record_failure(username)
        else:
            failed_logins.reset(username)
        return user

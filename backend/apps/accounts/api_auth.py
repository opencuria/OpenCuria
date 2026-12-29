"""
Django Ninja authentication classes for JWT-based and API key-based protection.

Uses the pluggable AuthBackend to validate JWT tokens. API key auth
delegates to ``APIKeyService``.

Pass all three to NinjaAPI(auth=[JWTAuth(), APIKeyBearer(), APIKeyInHeader()])
so Django Ninja tries each in order and accepts the first that succeeds.
Public endpoints that take credentials or links rate-limit each client with
``CredentialRateThrottle``.
"""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja.errors import AuthenticationError as NinjaAuthenticationError
from ninja.security import APIKeyHeader, HttpBearer
from ninja.throttling import AnonRateThrottle

from apps.accounts.auth_backends import get_auth_backend
from apps.accounts.models import User
from apps.accounts.services.api_keys import API_KEY_MARKER, APIKeyService
from apps.accounts.services.sessions import api_key_ref, session_ref
from common.exceptions import AuthenticationError
from common.tickets import EntryGrant

#: Request attribute holding the APIKey that authenticated the request.
API_KEY_ATTRIBUTE = "api_key"
#: Request attribute holding the ID of the login session of a JWT request.
LOGIN_SESSION_ATTRIBUTE = "login_session_id"


class CredentialRateThrottle(AnonRateThrottle):
    """Limit one credential endpoint per client address.

    ``NINJA_NUM_PROXIES`` decides which ``X-Forwarded-For`` entry is the client.
    """

    RATE = "10/m"

    def __init__(self, endpoint: str) -> None:
        self.scope = f"auth-{endpoint}"
        super().__init__(self.RATE)


class JWTAuth(HttpBearer):
    """
    Django Ninja HTTP Bearer authentication using JWT.

    Skips tokens that start with ``kai_`` so that API key tokens fall
    through to the next auth backend in the list.

    On successful authentication, ``request.user`` is set to the
    authenticated User instance.
    """

    def authenticate(self, request: HttpRequest, token: str) -> User | None:
        """
        Validate the Bearer token and return the User.

        Returns the User instance on success, None on failure
        (Django Ninja converts None to 401).
        """
        if token.startswith(API_KEY_MARKER):
            return None

        backend = get_auth_backend()

        try:
            authentication = backend.validate_access_token(token)
        except AuthenticationError:
            return None

        request.user = authentication.user
        setattr(request, LOGIN_SESSION_ATTRIBUTE, authentication.session_id)
        return authentication.user


class APIKeyBearer(HttpBearer):
    """
    Django Ninja HTTP Bearer authentication using long-lived API keys.

    Handles ``Authorization: Bearer kai_xxxx`` tokens. Tokens not
    starting with ``kai_`` are skipped so JWT tokens fall through to
    the JWTAuth backend.
    """

    def authenticate(self, request: HttpRequest, token: str) -> User | None:
        """
        Validate the API key token and return the User.

        Returns the User instance on success, None on failure.
        """
        if not token.startswith(API_KEY_MARKER):
            return None

        return _authenticate_api_key(request, token)


class APIKeyInHeader(APIKeyHeader):
    """
    Django Ninja API key header authentication.

    Handles ``X-API-Key: kai_xxxx`` for tools like n8n and Zapier
    that use a dedicated API key header rather than Authorization Bearer.
    """

    param_name = "X-API-Key"

    def authenticate(self, request: HttpRequest, key: str | None) -> User | None:
        """
        Validate the X-API-Key header value and return the User.

        Returns the User instance on success, None on failure.
        """
        if not key:
            return None
        return _authenticate_api_key(request, key)


def _authenticate_api_key(request: HttpRequest, token: str) -> User | None:
    """
    Shared API key validation logic used by both APIKeyBearer and APIKeyInHeader.

    Authenticates the token via ``APIKeyService``, sets request.user, and
    attaches the APIKey instance to ``request.api_key`` for permission
    checking downstream.
    """
    api_key = APIKeyService().authenticate(token)
    if api_key is None:
        return None

    request.user = api_key.user
    # Attach the full APIKey object so downstream code can check permissions;
    # HttpRequest declares no such attribute, hence the named constant.
    setattr(request, API_KEY_ATTRIBUTE, api_key)
    return api_key.user


def authenticated_user(request: HttpRequest) -> User:
    """Return the account that authenticated *request*.

    Every router authenticates with the classes above, which set
    ``request.user``; a request without an account is answered with 401.
    """
    user = request.user
    if not isinstance(user, User):
        raise NinjaAuthenticationError
    return user


def login_session_id(request: HttpRequest) -> uuid.UUID | None:
    """Return the login session of a JWT request; None for API keys."""
    session_id = getattr(request, LOGIN_SESSION_ATTRIBUTE, None)
    return session_id if isinstance(session_id, uuid.UUID) else None


def entry_grant(request: HttpRequest) -> EntryGrant:
    """Return the grant of a desktop or preview ticket this request asks for.

    The ticket belongs to the request's login session, or to its API key, and
    ends with it.
    """
    user = authenticated_user(request)
    session_id = login_session_id(request)
    if session_id is not None:
        return EntryGrant(user_id=user.id, session=session_ref(session_id))
    api_key = getattr(request, API_KEY_ATTRIBUTE, None)
    if api_key is None:
        raise NinjaAuthenticationError
    return EntryGrant(user_id=user.id, session=api_key_ref(api_key.id))


def check_api_key_permission(request: HttpRequest, permission: str) -> bool:
    """
    Check if the current request's API key grants the given permission.

    JWT-authenticated requests (no api_key attached) always pass — permissions
    only apply to API key authentication. Returns True if access is allowed.
    """
    api_key = getattr(request, API_KEY_ATTRIBUTE, None)
    if api_key is None:
        # JWT auth — full access
        return True
    return api_key.has_permission(permission)

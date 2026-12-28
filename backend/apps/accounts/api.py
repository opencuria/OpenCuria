"""
REST API endpoints for authentication.

Public endpoints (auth=None): login, refresh, providers, SSO callback and
password resets through a link. Logout, sessions, password and API key
management require a valid JWT: API keys never manage sign-ins or credentials.
"""

from __future__ import annotations

import contextlib
import uuid

from django.http import HttpRequest
from ninja import Router, Status
from ninja.errors import AuthenticationError as NinjaAuthenticationError
from ninja.throttling import UserRateThrottle

from apps.accounts.api_auth import (
    CredentialRateThrottle,
    JWTAuth,
    authenticated_user,
    login_session_id,
)
from apps.accounts.auth_backends import (
    DjangoJWTBackend,
    FailedLogins,
    TokenPair,
    get_auth_backend,
)
from apps.accounts.models import APIKey, APIKeyPermission
from apps.accounts.services.account import AccountService
from apps.accounts.services.api_keys import APIKeyService
from apps.accounts.services.password_reset import PasswordResetService
from apps.accounts.services.sessions import LoginSessionService
from apps.accounts.services.sso import KeycloakSsoService, get_sso_provider_config
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    LinkInvalidError,
    NotFoundError,
    ServiceError,
    TooManyAttemptsError,
)
from common.mail import EmailNotSentError, email_enabled

from .schemas import (
    APIKeyCreatedOut,
    APIKeyCreateIn,
    APIKeyOut,
    APIKeyPermissionOut,
    APIKeyUpdateIn,
    AuthProvidersOut,
    LoginIn,
    LoginSessionOut,
    PasswordChangeIn,
    PasswordForgotIn,
    PasswordResetIn,
    PasswordResetLinkIn,
    PasswordResetOut,
    RefreshIn,
    SsoCallbackIn,
    SsoProviderOut,
    TokenOut,
)

auth_router = Router(tags=["auth"])

#: Error responses carry a message and a machine-readable code.
ErrorBody = dict[str, str]


class AccountRateThrottle(UserRateThrottle):
    """Limit one credential endpoint of signed-in users per account."""

    RATE = "5/m"

    def __init__(self, endpoint: str) -> None:
        self.scope = f"account-{endpoint}"
        super().__init__(self.RATE)


def _error(status: int, exc: ServiceError) -> Status[ErrorBody]:
    return Status(status, {"detail": exc.message, "code": exc.code})


def _tokens(tokens: TokenPair) -> Status[TokenOut]:
    return Status(
        200,
        TokenOut(
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
        ),
    )


def _user_agent(request: HttpRequest) -> str:
    """Return the ``User-Agent`` a new session is listed with."""
    return request.headers.get("User-Agent", "")


def _api_key_out(api_key: APIKey) -> APIKeyOut:
    return APIKeyOut(
        id=api_key.id,
        name=api_key.name,
        key_prefix=api_key.key_prefix,
        is_active=api_key.is_active,
        created_at=api_key.created_at,
        last_used_at=api_key.last_used_at,
        expires_at=api_key.expires_at,
        permissions=api_key.permissions or [],
    )


@auth_router.post(
    "/login/",
    response={200: TokenOut, 401: dict, 429: dict},
    auth=None,
    throttle=CredentialRateThrottle("login"),
    summary="Login with email and password",
)
def login(
    request: HttpRequest, payload: LoginIn
) -> Status[TokenOut] | Status[ErrorBody]:
    """Authenticate user, open a login session and return its JWT tokens."""
    backend = get_auth_backend()

    try:
        user = backend.authenticate(
            email=payload.email,
            password=payload.password,
        )
    except TooManyAttemptsError as e:
        return _error(429, e)
    except AuthenticationError as e:
        return _error(401, e)

    return _tokens(backend.generate_tokens(user, _user_agent(request)))


@auth_router.post(
    "/refresh/",
    response={200: TokenOut, 401: dict},
    auth=None,
    throttle=CredentialRateThrottle("refresh"),
    summary="Refresh access token",
)
def refresh(
    request: HttpRequest, payload: RefreshIn
) -> Status[TokenOut] | Status[ErrorBody]:
    """Exchange a refresh token for a new token pair."""
    del request  # Ninja passes the request positionally; refresh needs the body.
    try:
        tokens = get_auth_backend().refresh_tokens(payload.refresh_token)
    except AuthenticationError as e:
        return _error(401, e)
    return _tokens(tokens)


@auth_router.get(
    "/providers/",
    response=AuthProvidersOut,
    auth=None,
    summary="Get available authentication providers",
)
def providers(request: HttpRequest) -> AuthProvidersOut:
    """Return available login methods for the current deployment."""
    del request  # Ninja passes the request positionally; the answer is global.
    provider = get_sso_provider_config()
    sso = SsoProviderOut(enabled=False)
    if provider is not None:
        sso = SsoProviderOut(
            enabled=True,
            provider=provider.provider,
            authorization_endpoint=provider.authorization_endpoint,
            client_id=provider.client_id,
            scope=provider.scope,
        )
    return AuthProvidersOut(
        password_enabled=True, sso=sso, email_enabled=email_enabled()
    )


@auth_router.post(
    "/sso/callback/",
    response={200: TokenOut, 401: dict, 403: dict},
    auth=None,
    throttle=CredentialRateThrottle("sso-callback"),
    summary="Exchange SSO authorization code for opencuria tokens",
)
def sso_callback(
    request: HttpRequest, payload: SsoCallbackIn
) -> Status[TokenOut] | Status[ErrorBody]:
    """Validate external SSO login, open a login session and return its tokens."""
    if get_sso_provider_config() is None:
        return Status(403, {"detail": "SSO is not enabled.", "code": "sso_disabled"})

    try:
        user = KeycloakSsoService().exchange_code_for_user(
            code=payload.code,
            redirect_uri=payload.redirect_uri,
        )
    except AuthenticationError as e:
        return _error(401, e)

    return _tokens(DjangoJWTBackend().generate_tokens(user, _user_agent(request)))


# ---------------------------------------------------------------------------
# Forgotten passwords
# ---------------------------------------------------------------------------


@auth_router.post(
    "/password/forgot/",
    response={204: None, 409: dict, 429: dict},
    auth=None,
    throttle=CredentialRateThrottle("password-forgot"),
    summary="Email a password reset link",
)
def forgot_password(
    request: HttpRequest, payload: PasswordForgotIn
) -> Status[None] | Status[ErrorBody]:
    """Email a reset link if the address has an account with a password.

    The answer never tells whether it has: unknown addresses get 204 as well.
    409 when this instance sends no email.
    """
    del request  # Ninja passes the request positionally; the body says it all.
    try:
        PasswordResetService().request_by_email(payload.email)
    except EmailNotSentError as e:
        return _error(409, e)
    return Status(204, None)


@auth_router.post(
    "/password/reset/check/",
    response={200: PasswordResetOut, 400: dict, 429: dict},
    auth=None,
    throttle=CredentialRateThrottle("password-reset-check"),
    summary="Check a password reset link",
)
def check_password_reset(
    request: HttpRequest, payload: PasswordResetLinkIn
) -> Status[PasswordResetOut] | Status[ErrorBody]:
    """Return the account of a link that still works, before a password is chosen."""
    del request  # Ninja passes the request positionally; the token says it all.
    try:
        user = PasswordResetService().user_of(payload.token)
    except LinkInvalidError as e:
        return _error(400, e)
    return Status(200, PasswordResetOut(email=user.email))


@auth_router.post(
    "/password/reset/",
    response={200: PasswordResetOut, 400: dict, 409: dict, 429: dict},
    auth=None,
    throttle=CredentialRateThrottle("password-reset"),
    summary="Set a new password through a reset link",
)
def reset_password(
    request: HttpRequest, payload: PasswordResetIn
) -> Status[PasswordResetOut] | Status[ErrorBody]:
    """Set a new password, end the link and all access from before.

    Every device is signed out; API keys and connected apps stop working.

    The account's failed logins are forgotten, so it can sign in right away.
    """
    del request  # Ninja passes the request positionally; the body says it all.
    try:
        user = PasswordResetService().reset(payload.token, payload.new_password)
    except (LinkInvalidError, InvalidRequestError) as e:
        return _error(400, e)
    except ConflictError as e:
        return _error(409, e)
    FailedLogins().reset(user.email)
    return Status(200, PasswordResetOut(email=user.email))


# ---------------------------------------------------------------------------
# Own sign-ins and password
# ---------------------------------------------------------------------------


def _current_session(request: HttpRequest) -> uuid.UUID:
    """Return the login session of a JWT request (every route below needs one)."""
    session_id = login_session_id(request)
    if session_id is None:
        raise NinjaAuthenticationError
    return session_id


@auth_router.post(
    "/logout/",
    response={204: None},
    auth=JWTAuth(),
    summary="Sign out this device",
)
def logout(request: HttpRequest) -> Status[None]:
    """End the session of this request: its tokens, previews and desktop viewers.

    The user's other devices stay signed in.
    """
    # A session that ended meanwhile is signed out either way.
    with contextlib.suppress(NotFoundError):
        LoginSessionService().end(
            authenticated_user(request), _current_session(request)
        )
    return Status(204, None)


@auth_router.get(
    "/sessions/",
    response=list[LoginSessionOut],
    auth=JWTAuth(),
    summary="List signed-in devices",
)
def list_sessions(request: HttpRequest) -> list[LoginSessionOut]:
    """Return the user's live sessions, most recently used first."""
    sessions = LoginSessionService().list(
        authenticated_user(request), _current_session(request)
    )
    return [
        LoginSessionOut(
            id=s.id,
            device=s.device,
            created_at=s.created_at,
            last_used_at=s.last_used_at,
            current=s.current,
        )
        for s in sessions
    ]


@auth_router.delete(
    "/sessions/",
    response={204: None},
    auth=JWTAuth(),
    summary="Sign out everywhere",
)
def end_all_sessions(request: HttpRequest) -> Status[None]:
    """End every session of the user, this one included, on every device."""
    LoginSessionService().end_all(authenticated_user(request))
    return Status(204, None)


@auth_router.delete(
    "/sessions/{session_id}/",
    response={204: None, 404: dict},
    auth=JWTAuth(),
    summary="Sign out one device",
)
def end_session(
    request: HttpRequest, session_id: uuid.UUID
) -> Status[None] | Status[ErrorBody]:
    """End one session of the user: its tokens, previews and desktop viewers."""
    try:
        LoginSessionService().end(authenticated_user(request), session_id)
    except NotFoundError as e:
        return _error(404, e)
    return Status(204, None)


@auth_router.post(
    "/password/",
    response={200: TokenOut, 400: dict, 409: dict, 429: dict},
    auth=JWTAuth(),
    throttle=AccountRateThrottle("password"),
    summary="Change password",
)
def change_password(
    request: HttpRequest, payload: PasswordChangeIn
) -> Status[TokenOut] | Status[ErrorBody]:
    """Set a new password and sign out every device.

    This device stays signed in: it gets the tokens of a new session. Wrong
    current passwords count as failed logins of the account.
    """
    user = authenticated_user(request)
    backend = get_auth_backend()
    account = AccountService()
    try:
        account.require_password(user)
        backend.authenticate(user.email, payload.current_password)
        account.change_password(user, payload.new_password)
    except TooManyAttemptsError as e:
        return _error(429, e)
    except AuthenticationError:
        return Status(
            400,
            {
                "detail": "The current password is wrong.",
                "code": "wrong_password",
            },
        )
    except ConflictError as e:
        return _error(409, e)
    except InvalidRequestError as e:
        return _error(400, e)
    return _tokens(backend.generate_tokens(user, _user_agent(request)))


# ---------------------------------------------------------------------------
# API key management — JWT sessions only; API keys must not manage credentials.
# ---------------------------------------------------------------------------


@auth_router.get(
    "/api-keys/",
    response=list[APIKeyOut],
    auth=JWTAuth(),
    summary="List API keys",
)
def list_api_keys(request: HttpRequest) -> list[APIKeyOut]:
    """Return all API keys for the authenticated user. Raw tokens are never returned."""
    keys = APIKeyService().list_keys(authenticated_user(request))
    return [_api_key_out(k) for k in keys]


@auth_router.post(
    "/api-keys/",
    response={201: APIKeyCreatedOut, 400: dict},
    auth=JWTAuth(),
    summary="Create API key",
)
def create_api_key(
    request: HttpRequest, payload: APIKeyCreateIn
) -> Status[APIKeyCreatedOut] | Status[ErrorBody]:
    """
    Create a new long-lived API key.

    The raw token is returned **once** in the response and cannot be retrieved again.
    Store it securely — opencuria only stores a SHA-256 hash.
    """
    try:
        api_key, raw_token = APIKeyService().create_key(
            user=authenticated_user(request),
            name=payload.name,
            expires_at=payload.expires_at,
            permissions=payload.permissions,
        )
    except ServiceError as e:
        return _error(400, e)

    return Status(
        201,
        APIKeyCreatedOut(**_api_key_out(api_key).model_dump(), key=raw_token),
    )


@auth_router.patch(
    "/api-keys/{key_id}/",
    response={200: APIKeyOut, 400: dict, 404: dict},
    auth=JWTAuth(),
    summary="Update API key permissions",
)
def update_api_key(
    request: HttpRequest, key_id: uuid.UUID, payload: APIKeyUpdateIn
) -> Status[APIKeyOut] | Status[ErrorBody]:
    """Update the permissions of an existing API key."""
    try:
        api_key = APIKeyService().update_permissions(
            user=authenticated_user(request),
            key_id=key_id,
            permissions=payload.permissions,
        )
    except NotFoundError:
        return Status(404, {"detail": "API key not found.", "code": "not_found"})
    except ServiceError as e:
        return _error(400, e)

    return Status(200, _api_key_out(api_key))


@auth_router.delete(
    "/api-keys/{key_id}/",
    response={204: None, 404: dict},
    auth=JWTAuth(),
    summary="Revoke API key",
)
def delete_api_key(
    request: HttpRequest, key_id: uuid.UUID
) -> Status[None] | Status[ErrorBody]:
    """
    Revoke an API key.

    Sets ``is_active=False`` immediately. The key can no longer be used
    for authentication. Only the owner can revoke their own keys.
    """
    try:
        APIKeyService().revoke(user=authenticated_user(request), key_id=key_id)
    except NotFoundError:
        return Status(404, {"detail": "API key not found.", "code": "not_found"})
    return Status(204, None)


@auth_router.get(
    "/api-key-permissions/",
    response=list[APIKeyPermissionOut],
    summary="List available API key permissions",
    auth=None,
)
def list_api_key_permissions(request: HttpRequest) -> list[APIKeyPermissionOut]:
    """Return all available permission strings with descriptions."""
    del request  # Ninja passes the request positionally; the list is global.
    permission_descriptions = {
        APIKeyPermission.WORKSPACES_READ: "List and view workspaces",
        APIKeyPermission.WORKSPACES_CREATE: "Create new workspaces",
        APIKeyPermission.WORKSPACES_UPDATE: "Update workspace metadata",
        APIKeyPermission.WORKSPACES_STOP: "Stop running workspaces",
        APIKeyPermission.WORKSPACES_RESUME: "Resume stopped workspaces",
        APIKeyPermission.WORKSPACES_DELETE: "Delete workspaces",
        APIKeyPermission.WORKSPACES_GIT_READ: (
            "View git status, diffs and commit details"
        ),
        APIKeyPermission.WORKSPACES_GIT_WRITE: (
            "Run git operations (stage, commit, branches, merge, fetch/pull/push)"
        ),
        APIKeyPermission.TERMINAL_ACCESS: "Open interactive terminal sessions",
        APIKeyPermission.WORKSPACES_PROCESSES_READ: (
            "List and view background processes"
        ),
        APIKeyPermission.WORKSPACES_PROCESSES_RUN: (
            "Start and stop background processes"
        ),
        APIKeyPermission.RUNNERS_READ: "List and view runners",
        APIKeyPermission.RUNNERS_WRITE: "Register runners and change their settings",
        APIKeyPermission.ORGANIZATIONS_READ: "List and view organizations",
        APIKeyPermission.ORGANIZATIONS_WRITE: "Create organizations",
        APIKeyPermission.CREDENTIALS_READ: "View credentials (metadata only)",
        APIKeyPermission.CREDENTIALS_WRITE: "Create, update, delete credentials",
        APIKeyPermission.ORG_CREDENTIAL_SERVICES_READ: (
            "List organization credential service activations"
        ),
        APIKeyPermission.ORG_CREDENTIAL_SERVICES_WRITE: (
            "Activate and deactivate organization credential services"
        ),
        APIKeyPermission.IMAGES_READ: "List and view images",
        APIKeyPermission.IMAGES_CREATE: "Capture images from workspaces",
        APIKeyPermission.IMAGES_DELETE: "Delete images",
        APIKeyPermission.IMAGES_CLONE: "Create workspaces from images",
        APIKeyPermission.IMAGE_DEFINITIONS_READ: "List image definitions",
        APIKeyPermission.IMAGE_DEFINITIONS_WRITE: (
            "Create, update and delete image definitions"
        ),
        APIKeyPermission.IMAGE_DEFINITIONS_MANAGE_RUNNERS: (
            "Assign, activate, deactivate and rebuild image definitions on runners"
        ),
        APIKeyPermission.SKILLS_READ: "List the skills of usable plugins",
        APIKeyPermission.PLUGINS_READ: "List and view plugins",
        APIKeyPermission.PLUGINS_WRITE: (
            "Create, update, delete plugins and manage activations"
        ),
        APIKeyPermission.HARNESS_READ: "List and view harness sessions",
        APIKeyPermission.HARNESS_RUN: "Create harness sessions and send prompts",
        APIKeyPermission.HARNESS_PERMISSIONS: "Resolve harness permission requests",
        APIKeyPermission.HARNESS_PROVIDERS: "Manage provider connections",
        APIKeyPermission.MCP: (
            "Use OpenCuria's MCP server (Claude, Claude Code, Cursor) with all "
            "its tools in every organization"
        ),
    }

    return [
        APIKeyPermissionOut(
            value=perm.value,
            label=perm.value.replace(":", " → ").replace("_", " ").title(),
            description=permission_descriptions.get(perm, ""),
            group=perm.value.split(":")[0],
        )
        for perm in APIKeyPermission
    ]

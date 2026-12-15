"""Backends of published apps: processes in the workspace an app came from.

An app addresses a backend as ``http://<process>.opencuria.local``. The
OpenCuria mobile app attaches an app session token to such requests; this
service issues the tokens and turns a valid one into the gateway's
:class:`BackendGrant` for the app's workspace. Resolving and forwarding are
the gateway's (``apps.gateway``).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from asgiref.sync import sync_to_async
from django.core import signing
from django.utils import timezone

from apps.gateway.services.backends import BackendError, BackendGrant
from apps.gateway.services.ports import GatewayRunners
from apps.mobile_apps.gateway_protocol import gateway_path
from apps.mobile_apps.repositories import AppRepository
from apps.runners.services.composition import get_runner_service
from common.exceptions import ConflictError, NotFoundError
from common.workspace_sharing import WorkspaceAccess

#: App session tokens: signed, scoped to one app and its owner.
SESSION_SALT = "opencuria.mobile_apps.gateway_session"
SESSION_TTL = timedelta(hours=12)


@dataclass(frozen=True)
class GatewaySession:
    """What the OpenCuria app needs to route an app's backend requests."""

    token: str
    #: Gateway path of the app on the server (append ``/<label>/<port>/...``).
    path: str
    expires_at: datetime


@dataclass(frozen=True)
class SessionClaims:
    """The app and owner an app session token was issued for."""

    app_id: uuid.UUID
    organization_id: uuid.UUID
    owner_id: int


class AppBackendService:
    """Issues app session tokens and grants their requests a workspace."""

    def __init__(
        self,
        repository: type[AppRepository] = AppRepository,
        runners: Callable[[], GatewayRunners] = get_runner_service,
    ) -> None:
        self.apps = repository
        self._runners = runners

    def issue_session(
        self, app_id: uuid.UUID, *, organization_id: uuid.UUID, owner_id: int
    ) -> GatewaySession:
        """Issue the token that lets the user's device reach the app's backends.

        Raises:
            NotFoundError: For unknown or foreign apps.
            ConflictError: When the app's workspace is gone or no longer
                the user's or shared with them.
        """
        app = self.apps.get_owned(app_id, organization_id, owner_id)
        if app is None:
            raise NotFoundError("App", str(app_id))
        if (
            app.workspace_id is None
            or not self._runners().workspace_access.has_active_access(
                owner_id,
                app.workspace_id,
                organization_id=organization_id,
                access=WorkspaceAccess.PREVIEWS,
            )
        ):
            raise ConflictError(
                "The workspace this app was published from no longer exists."
            )
        token = signing.dumps(
            {"a": str(app.id), "o": str(organization_id), "u": owner_id},
            salt=SESSION_SALT,
            compress=False,
        )
        return GatewaySession(
            token=token,
            path=gateway_path(app.id),
            expires_at=timezone.now() + SESSION_TTL,
        )

    @staticmethod
    def verify_session(token: str, app_id: str) -> SessionClaims:
        """Return the claims of a valid token issued for *app_id*.

        Raises:
            BackendError: 401 for missing, foreign, expired or forged tokens.
        """
        denied = BackendError(
            "Open the app from OpenCuria to reach its backend.",
            status=401,
            code="backend_session_invalid",
        )
        if not token:
            raise denied
        try:
            claims = signing.loads(token, salt=SESSION_SALT, max_age=SESSION_TTL)
            parsed = SessionClaims(
                app_id=uuid.UUID(str(claims["a"])),
                organization_id=uuid.UUID(str(claims["o"])),
                owner_id=int(claims["u"]),
            )
        except (signing.BadSignature, KeyError, TypeError, ValueError) as exc:
            raise denied from exc
        if str(parsed.app_id) != app_id.lower():
            raise denied
        return parsed

    async def grant(self, token: str, app_id: str) -> BackendGrant:
        """Return the grant of a valid session token: its app's workspace.

        Raises:
            BackendError: 401 for invalid tokens, 404 when the app or its
                workspace is gone.
        """
        claims = self.verify_session(token, app_id)
        app = await sync_to_async(self.apps.get_owned)(
            claims.app_id, claims.organization_id, claims.owner_id
        )
        if app is None:
            raise BackendError(
                "This app is no longer available on the server.",
                status=404,
                code="backend_app_not_found",
            )
        if app.workspace_id is None:
            raise BackendError(
                "The workspace this app was published from no longer exists.",
                status=404,
                code="backend_workspace_not_found",
            )
        return BackendGrant(
            workspace_id=app.workspace_id,
            organization_id=claims.organization_id,
            user_id=claims.owner_id,
        )

"""Mobile registration and the server's push proxy settings.

Members register with their session (JWT); the app's native code reports the
shown Live Activity with the device's activity key, also in the background.
"""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Router, Status
from ninja.security import HttpBearer

from apps.accounts.api_auth import JWTAuth, authenticated_user, login_session_id
from apps.notifications.services.devices import NotificationService
from common.api_errors import error_status
from common.exceptions import AuthenticationError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

from .schemas import (
    ActivityRegistrationIn,
    ActivitySnapshotOut,
    DeviceOut,
    DeviceRegistrationIn,
    PushCapabilitiesOut,
)

notification_router = Router(tags=["mobile notifications"], auth=JWTAuth())
_SERVICE_ERRORS = (NotFoundError, AuthenticationError, ValueError)


#: Request attribute holding the presented activity key.
_ACTIVITY_KEY_ATTRIBUTE = "activity_key"


class ActivityKeyAuth(HttpBearer):
    """A device's activity key as bearer token; the service checks it."""

    def authenticate(self, request: HttpRequest, token: str) -> str | None:
        """Keep the presented key for the endpoint; an empty one gets 401."""
        setattr(request, _ACTIVITY_KEY_ATTRIBUTE, token)
        return token or None


def _error(exc: Exception) -> Status[ErrorOut]:
    if isinstance(exc, NotFoundError):
        return error_status(404, exc)
    if isinstance(exc, AuthenticationError):
        return error_status(403, exc)
    return Status(
        400, ErrorOut(detail=str(exc), code="invalid_notification_configuration")
    )


ERRORS = {400: ErrorOut, 403: ErrorOut, 404: ErrorOut}


@notification_router.get(
    "/capabilities/", response={200: PushCapabilitiesOut, **ERRORS}
)
def capabilities(request: HttpRequest) -> PushCapabilitiesOut | Status[ErrorOut]:
    """Tell the app which push proxy and server key to register with."""
    try:
        settings = NotificationService().capabilities(
            authenticated_user(request), get_organization_id(request)
        )
    except _SERVICE_ERRORS as exc:
        return _error(exc)
    return PushCapabilitiesOut.model_validate(settings)


@notification_router.put("/devices/{device_id}/", response={200: DeviceOut, **ERRORS})
def register_device(
    request: HttpRequest, device_id: uuid.UUID, payload: DeviceRegistrationIn
) -> DeviceOut | Status[ErrorOut]:
    """Save this installation's opt-in, proxy handle and encryption key."""
    try:
        device = NotificationService().register(
            authenticated_user(request),
            get_organization_id(request),
            device_id,
            payload,
            login_session_id=login_session_id(request),
        )
    except _SERVICE_ERRORS as exc:
        return _error(exc)
    return DeviceOut.model_validate(device)


@notification_router.delete("/devices/{device_id}/", response={204: None, **ERRORS})
def unregister_device(
    request: HttpRequest, device_id: uuid.UUID
) -> Status[None] | Status[ErrorOut]:
    """Revoke a device and its pending deliveries; repeated deletion is safe."""
    try:
        NotificationService().unregister(
            authenticated_user(request), get_organization_id(request), device_id
        )
    except _SERVICE_ERRORS as exc:
        return _error(exc)
    return Status(204, None)


@notification_router.put(
    "/devices/{device_id}/activity/",
    response={204: None, **ERRORS},
    auth=ActivityKeyAuth(),
)
def register_activity(
    request: HttpRequest, device_id: uuid.UUID, payload: ActivityRegistrationIn
) -> Status[None] | Status[ErrorOut]:
    """Report the Live Activity the device shows (its token handle), or none."""
    try:
        key = str(getattr(request, _ACTIVITY_KEY_ATTRIBUTE, ""))
        NotificationService().register_activity(device_id, key, payload)
    except _SERVICE_ERRORS as exc:
        return _error(exc)
    return Status(204, None)


@notification_router.get(
    "/devices/{device_id}/activity/",
    response={200: ActivitySnapshotOut, **ERRORS},
    by_alias=True,
)
def activity_snapshot(
    request: HttpRequest, device_id: uuid.UUID
) -> ActivitySnapshotOut | Status[ErrorOut]:
    """Hydrate the lock-screen state after reconnect and foreground activation."""
    try:
        snapshot = NotificationService().snapshot(
            authenticated_user(request), get_organization_id(request), device_id
        )
    except _SERVICE_ERRORS as exc:
        return _error(exc)
    return ActivitySnapshotOut.model_validate(snapshot)

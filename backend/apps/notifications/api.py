"""JWT-only mobile registration and the server's push proxy settings."""

from __future__ import annotations

import uuid
from typing import Any

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import JWTAuth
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
def capabilities(request: HttpRequest) -> Any:
    """Tell the app which push proxy and server key to register with."""
    try:
        return NotificationService().capabilities(
            request.user, get_organization_id(request)
        )
    except (NotFoundError, AuthenticationError, ValueError) as exc:
        return _error(exc)


@notification_router.put("/devices/{device_id}/", response={200: DeviceOut, **ERRORS})
def register_device(
    request: HttpRequest, device_id: uuid.UUID, payload: DeviceRegistrationIn
) -> Any:
    """Save this installation's opt-in, proxy handle and encryption key."""
    try:
        return NotificationService().register(
            request.user, get_organization_id(request), device_id, payload
        )
    except (NotFoundError, AuthenticationError, ValueError) as exc:
        return _error(exc)


@notification_router.delete("/devices/{device_id}/", response={204: None, **ERRORS})
def unregister_device(request: HttpRequest, device_id: uuid.UUID) -> Any:
    """Revoke a device and its pending deliveries; repeated deletion is safe."""
    try:
        NotificationService().unregister(
            request.user, get_organization_id(request), device_id
        )
        return Status(204, None)
    except (NotFoundError, AuthenticationError, ValueError) as exc:
        return _error(exc)


@notification_router.put(
    "/devices/{device_id}/activity/", response={204: None, **ERRORS}
)
def register_activity(
    request: HttpRequest, device_id: uuid.UUID, payload: ActivityRegistrationIn
) -> Any:
    """Register a Live Activity handle and immediately reconcile its state."""
    try:
        NotificationService().register_activity(
            request.user, get_organization_id(request), device_id, payload
        )
        return Status(204, None)
    except (NotFoundError, AuthenticationError, ValueError) as exc:
        return _error(exc)


@notification_router.get(
    "/devices/{device_id}/activity/", response={200: ActivitySnapshotOut, **ERRORS}
)
def activity_snapshot(request: HttpRequest, device_id: uuid.UUID) -> Any:
    """Hydrate the lock-screen state after reconnect and foreground activation."""
    try:
        return NotificationService().snapshot(
            request.user, get_organization_id(request), device_id
        )
    except (NotFoundError, AuthenticationError, ValueError) as exc:
        return _error(exc)

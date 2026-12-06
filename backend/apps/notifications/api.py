"""JWT-only mobile registration and the server's push proxy settings."""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import JWTAuth, authenticated_user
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
    "/devices/{device_id}/activity/", response={204: None, **ERRORS}
)
def register_activity(
    request: HttpRequest, device_id: uuid.UUID, payload: ActivityRegistrationIn
) -> Status[None] | Status[ErrorOut]:
    """Register a Live Activity handle and immediately reconcile its state."""
    try:
        NotificationService().register_activity(
            authenticated_user(request),
            get_organization_id(request),
            device_id,
            payload,
        )
    except _SERVICE_ERRORS as exc:
        return _error(exc)
    return Status(204, None)


@notification_router.get(
    "/devices/{device_id}/activity/", response={200: ActivitySnapshotOut, **ERRORS}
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

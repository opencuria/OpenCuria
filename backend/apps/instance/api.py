"""Endpoints about the installation itself, for instance admins only."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeAlias

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.execution.administration import finishing_runs
from apps.instance.schemas import InstanceUpdateIn, InstanceUpdateOut
from apps.instance.services.updates import InstanceUpdate, InstanceUpdateService
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import AuthenticationError
from common.schemas import ErrorOut

instance_router = Router(tags=["instance"])

Answer: TypeAlias = (
    Status[InstanceUpdateOut] | Status[ErrorOut] | Status[dict[str, str]]
)


def _service() -> InstanceUpdateService:
    return InstanceUpdateService(finishing_runs=finishing_runs)


def _answer(call: Callable[[], InstanceUpdate]) -> Answer:
    try:
        update = call()
    except AuthenticationError as exc:
        return error_status(403, exc)
    return Status(
        200,
        InstanceUpdateOut(
            version=str(update.version),
            available=str(update.available) if update.available else None,
            changes_url=update.changes_url,
            command=update.command,
            check_enabled=update.check_enabled,
            checked_at=update.checked_at,
            finishing_runs=update.finishing_runs,
        ),
    )


@instance_router.get("/update/", response={200: InstanceUpdateOut, 403: ErrorOut})
def get_instance_update(request: HttpRequest) -> Answer:
    """Return the installed version and whether a newer release is out.

    Once a day this asks the project's GitHub, for up to three seconds.
    """
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_READ):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_READ.value)
    user = authenticated_user(request)
    return _answer(lambda: _service().status(user))


@instance_router.patch("/update/", response={200: InstanceUpdateOut, 403: ErrorOut})
def change_instance_update(request: HttpRequest, payload: InstanceUpdateIn) -> Answer:
    """Switch the daily check for a newer release on or off."""
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_WRITE.value)
    user = authenticated_user(request)
    return _answer(lambda: _service().set_enabled(user, enabled=payload.check_enabled))

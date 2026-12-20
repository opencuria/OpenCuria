"""REST adapter for test logins and the desktop viewer's login menu.

Mounted under ``/workspaces/`` next to the runners' workspace routes: the
harness owns filling logins into the shared workspace browser, the runners
app the workspace access rules and the desktop input.
"""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.browser.login_menu import DesktopFill, LoginMenuService
from apps.harness.presenters import login_files_out
from apps.harness.schemas import (
    DesktopLoginFillIn,
    DesktopLoginFillOut,
    DesktopLoginsOut,
    DesktopWebsiteLoginOut,
    TestLoginsOut,
)
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

login_router = Router(tags=["workspaces"])

#: The workspace did not answer a lookup: its runner, the guest or a command.
_UNREACHABLE = (RuntimeError, TimeoutError, OSError)
_RESPONSES = {403: ErrorOut, 404: ErrorOut, 409: ErrorOut}

Answer = (
    Status[TestLoginsOut]
    | Status[DesktopLoginsOut]
    | Status[DesktopLoginFillOut]
    | Status[ErrorOut]
    | Status[dict[str, str]]
)


def _unreachable(exc: BaseException) -> Status[ErrorOut]:
    del exc  # Runner and guest errors may quote paths; the answer stays generic.
    return Status(
        409,
        ErrorOut(
            detail="The workspace did not answer; try again when it runs.",
            code="workspace_unreachable",
        ),
    )


def _failure(exc: NotFoundError | ConflictError) -> Status[ErrorOut]:
    return error_status(404 if isinstance(exc, NotFoundError) else 409, exc)


@login_router.get(
    "/{workspace_id}/test-logins/",
    response={200: TestLoginsOut, **_RESPONSES},
    summary="List the test logins of a workspace's apps",
)
async def workspace_test_logins(
    request: HttpRequest, workspace_id: uuid.UUID
) -> Answer:
    """Return each repository's ``.opencuria/test-logins.json`` with its errors.

    Test logins are test data of the user's own app, so their passwords are
    part of the answer (to show and copy).
    """
    if not check_api_key_permission(
        request, APIKeyPermission.WORKSPACES_PROCESSES_READ
    ):
        return api_key_permission_denied(
            APIKeyPermission.WORKSPACES_PROCESSES_READ.value
        )
    try:
        files = await LoginMenuService().workspace_test_logins(
            workspace_id,
            user=authenticated_user(request),
            organization_id=get_organization_id(request),
        )
    except (NotFoundError, ConflictError) as exc:
        return _failure(exc)
    except _UNREACHABLE as exc:
        return _unreachable(exc)
    return Status(200, TestLoginsOut(files=login_files_out(files)))


@login_router.get(
    "/{workspace_id}/desktop/logins/",
    response={200: DesktopLoginsOut, **_RESPONSES},
    summary="List the logins that fit the desktop browser's active tab",
)
async def desktop_logins(request: HttpRequest, workspace_id: uuid.UUID) -> Answer:
    """Return the test and website logins for the active tab's origin.

    Website logins are named with their user name only: the menu fills them
    and never shows or copies their secrets.
    """
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    try:
        found = await LoginMenuService().desktop_logins(
            workspace_id,
            user=authenticated_user(request),
            organization_id=get_organization_id(request),
        )
    except (NotFoundError, ConflictError) as exc:
        return _failure(exc)
    except _UNREACHABLE as exc:
        return _unreachable(exc)
    return Status(
        200,
        DesktopLoginsOut(
            origin=found.origin,
            test_logins=login_files_out(found.test_files),
            website_logins=[
                DesktopWebsiteLoginOut(
                    id=login.id, name=login.name, username=login.username
                )
                for login in found.website_logins
            ],
        ),
    )


@login_router.post(
    "/{workspace_id}/desktop/logins/fill/",
    response={200: DesktopLoginFillOut, 400: ErrorOut, **_RESPONSES},
    summary="Fill a login into the desktop browser's active tab",
)
async def fill_desktop_login(
    request: HttpRequest, workspace_id: uuid.UUID, payload: DesktopLoginFillIn
) -> Answer:
    """Fill a test or website login while the viewer holds the desktop input.

    Agents wait meanwhile and observe nothing of the fill. Nothing is
    submitted; the user does that.
    """
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    if bool(payload.test_login) == (payload.credential_id is not None):
        return Status(
            400,
            ErrorOut(
                detail="Name either a test login or a website login.",
                code="validation_error",
            ),
        )
    try:
        result = await LoginMenuService().fill(
            workspace_id,
            DesktopFill(
                viewer_client_id=payload.viewer_client_id,
                origin=payload.origin,
                test_login=payload.test_login,
                credential_id=payload.credential_id,
            ),
            user=authenticated_user(request),
            organization_id=get_organization_id(request),
        )
    except (NotFoundError, ConflictError) as exc:
        return _failure(exc)
    except _UNREACHABLE as exc:
        return _unreachable(exc)
    return Status(
        200,
        DesktopLoginFillOut.model_validate(
            {
                "status": result.status,
                "origin": result.origin,
                "filled": list(result.filled),
            }
        ),
    )

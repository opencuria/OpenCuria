"""REST API of the web previews: open a process's preview, get an entry URL.

The proxy in front asks ``/tls/`` before it gets a preview host's certificate.
"""

from __future__ import annotations

from django.http import HttpRequest
from ninja import Query, Router, Status

from apps.accounts.api_auth import (
    authenticated_user,
    check_api_key_permission,
    entry_grant,
)
from apps.accounts.models import APIKeyPermission
from apps.harness.presenters import login_files_out
from apps.harness.schemas import TestLoginsOut
from apps.previews.schemas import (
    PreviewEntryIn,
    PreviewEntryOut,
    PreviewOpenIn,
    PreviewOut,
    PreviewTestLoginsQuery,
)
from apps.previews.services import PreviewService
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

preview_router = Router(tags=["previews"])

#: Opening a preview can start its process and resume the workspace.
_PERMISSION = APIKeyPermission.WORKSPACES_PROCESSES_RUN

Answer = (
    Status[PreviewOut]
    | Status[PreviewEntryOut]
    | Status[TestLoginsOut]
    | Status[ErrorOut]
    | Status[dict[str, str]]
    | Status[None]
)


@preview_router.post(
    "/",
    response={200: PreviewOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Open the web preview of a process",
)
async def open_preview(request: HttpRequest, payload: PreviewOpenIn) -> Answer:
    """Return the preview of a persistent process, assigning it on first use."""
    if not check_api_key_permission(request, _PERMISSION):
        return api_key_permission_denied(_PERMISSION.value)
    try:
        preview = await PreviewService().open(
            payload.workspace_id,
            payload.process,
            user=authenticated_user(request),
            organization_id=get_organization_id(request),
        )
    except NotFoundError as exc:
        return error_status(404, exc)
    except ConflictError as exc:
        return error_status(409, exc)
    return Status(
        200,
        PreviewOut(
            key=preview.key,
            url=preview.url,
            workspace_id=preview.workspace_id,
            process_id=preview.process_id,
            process_name=preview.process_name,
        ),
    )


@preview_router.get(
    "/tls/",
    auth=None,
    response={204: None, 404: ErrorOut},
    summary="Whether a preview host may get a TLS certificate",
)
def preview_certificate(request: HttpRequest, domain: str = "") -> Answer:
    """Answer the proxy's on-demand TLS question (Caddy's ``ask``).

    204 for the host of an existing preview, which then gets a certificate on
    its first visit; 404 for every other name.
    """
    del request  # Ninja passes the request positionally; the query is enough.
    if not PreviewService().certificate_allowed(domain):
        return Status(
            404,
            ErrorOut(detail="No preview has this host.", code="preview_not_found"),
        )
    return Status(204, None)


@preview_router.post(
    "/{key}/entry/",
    response={200: PreviewEntryOut, 403: ErrorOut, 404: ErrorOut},
    summary="Issue a single-use entry URL of a preview",
)
def preview_entry(request: HttpRequest, key: str, payload: PreviewEntryIn) -> Answer:
    """Return the URL that logs this browser into the preview at ``path``.

    Its ticket works once and for a minute; the preview then keeps the
    browser logged in with a cookie of its own host until the session that
    asked ends.
    """
    if not check_api_key_permission(request, _PERMISSION):
        return api_key_permission_denied(_PERMISSION.value)
    try:
        entry = PreviewService().entry(
            key,
            payload.path,
            grant=entry_grant(request),
            organization_id=get_organization_id(request),
        )
    except NotFoundError as exc:
        return error_status(404, exc)
    return Status(200, PreviewEntryOut(url=entry.url, expires_in=entry.expires_in))


@preview_router.get(
    "/{key}/test-logins/",
    response={200: TestLoginsOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="List the test logins of a preview page's app",
)
async def preview_test_logins(
    request: HttpRequest, key: str, query: Query[PreviewTestLoginsQuery]
) -> Answer:
    """Return the test logins of ``http://localhost:<port>``, which the page shows.

    *key* names the preview (or one of its port views); *port* is the
    workspace port of the page, as the preview's bridge reports it. The
    web app fills and copies them; secret website logins are never offered
    in previews.
    """
    if not check_api_key_permission(
        request, APIKeyPermission.WORKSPACES_PROCESSES_READ
    ):
        return api_key_permission_denied(
            APIKeyPermission.WORKSPACES_PROCESSES_READ.value
        )
    try:
        found = await PreviewService().test_logins(
            key,
            query.port,
            user_id=authenticated_user(request).id,
            organization_id=get_organization_id(request),
        )
    except NotFoundError as exc:
        return error_status(404, exc)
    except ConflictError as exc:
        return error_status(409, exc)
    except (RuntimeError, TimeoutError, OSError):
        return Status(
            409,
            ErrorOut(
                detail="The workspace did not answer; try again when it runs.",
                code="workspace_unreachable",
            ),
        )
    return Status(
        200, TestLoginsOut(origin=found.origin, files=login_files_out(found.files))
    )

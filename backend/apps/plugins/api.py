"""REST API endpoints for the plugins app.

``/api/v1/plugins/`` manages plugins; ``/api/v1/skills/`` lists the skills of
those plugins that the user can select for chats and scheduled tasks.

Thin adapter layer — validates input, delegates to the services, and
formats responses. No business logic or direct ORM access here. The
workspace-scoped plugin listing lives with the other workspace routers in
``apps.runners.api.workspaces``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from typing import TypeVar

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.organizations.services import OrganizationService
from apps.plugins.schemas import (
    PluginActivationIn,
    PluginCreateIn,
    PluginCredentialRequirementIn,
    PluginOut,
    PluginPayload,
    PluginUpdateIn,
    SkillOut,
)
from apps.plugins.services.plugins import (
    PluginChanges,
    PluginComponents,
    PluginDraft,
    PluginEditor,
    PluginPermissionError,
    PluginService,
)
from apps.plugins.services.skills import PluginSkillService
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

_Body = TypeVar("_Body")
#: A plugins answer: the body, an error, or the missing API key scope.
Answer = Status[_Body] | Status[ErrorOut] | Status[dict[str, str]]


def _stores_credentials(
    requirements: Sequence[PluginCredentialRequirementIn] | None,
) -> bool:
    """Whether a payload creates credential services or credential values."""
    return any(
        item.value is not None or item.new_service is not None
        for item in requirements or []
    )


def _write_scopes_missing(
    request: HttpRequest,
    requirements: Sequence[PluginCredentialRequirementIn] | None,
) -> Status[dict[str, str]] | None:
    """Refuse keys without plugin write (or credential write, for secrets)."""
    if not check_api_key_permission(request, APIKeyPermission.PLUGINS_WRITE):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    if _stores_credentials(requirements) and (
        not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_WRITE)
    ):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_WRITE.value)
    return None


def _editor(request: HttpRequest) -> PluginEditor:
    """Return the caller in the active organization and whether they administer it."""
    user = authenticated_user(request)
    org_id = get_organization_id(request)
    org_service = OrganizationService()
    org_service.require_membership(user, org_id)
    return PluginEditor(
        org_id, user, admin=org_service.get_user_role(user, org_id) == "admin"
    )


def _guarded(
    call: Callable[[], Status[_Body]], *, not_found: int = 404
) -> Status[_Body] | Status[ErrorOut]:
    """Run a service call and map its errors to ``{detail, code}`` responses."""
    try:
        return call()
    except PluginPermissionError as exc:
        return error_status(403, exc)
    except NotFoundError as exc:
        return error_status(not_found, exc)
    except ConflictError as exc:
        return error_status(409, exc)
    except ValueError as exc:
        return Status(400, ErrorOut(detail=str(exc), code="validation_error"))


def _plugin_to_out(payload: PluginPayload) -> PluginOut:
    """Map a serialized plugin to its output schema (validated like input)."""
    return PluginOut.model_validate(payload)


# ===========================================================================
# Plugin Router — /api/v1/plugins/
# ===========================================================================

plugin_router = Router(tags=["plugins"])


@plugin_router.get(
    "/",
    response={200: list[PluginOut], 403: ErrorOut},
    summary="List plugins",
)
def list_plugins(request: HttpRequest) -> Answer[list[PluginOut]]:
    """Return built-in, organization and the caller's personal plugins.

    Members get only built-in and organization plugins released for the
    organization, without their MCP server configuration.
    """
    if not check_api_key_permission(request, APIKeyPermission.PLUGINS_READ):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_READ.value)
    editor = _editor(request)
    payloads = PluginService().list_visible(
        org_id=editor.org_id, user=editor.user, admin=editor.admin
    )
    return Status(200, [_plugin_to_out(p) for p in payloads])


@plugin_router.post(
    "/",
    response={201: PluginOut, 400: ErrorOut, 403: ErrorOut, 409: ErrorOut},
    summary="Create a plugin",
)
def create_plugin(request: HttpRequest, payload: PluginCreateIn) -> Answer[PluginOut]:
    """Create a personal plugin, or (admins only) an organization plugin."""
    refusal = _write_scopes_missing(request, payload.credential_requirements)
    if refusal is not None:
        return refusal
    editor = _editor(request)
    return _guarded(
        lambda: Status(
            201,
            _plugin_to_out(
                PluginService().create_plugin(
                    editor,
                    PluginDraft(
                        name=payload.name,
                        slug=payload.slug,
                        scope=payload.scope,
                        description=payload.description,
                        enabled=payload.enabled,
                        published=payload.published,
                    ),
                    PluginComponents(
                        skills=[s.model_dump() for s in payload.skills],
                        mcp_servers=[m.model_dump() for m in payload.mcp_servers],
                        credential_requirements=[
                            r.model_dump() for r in payload.credential_requirements
                        ],
                    ),
                )
            ),
        ),
        not_found=400,
    )


def _components(payload: PluginUpdateIn) -> PluginComponents:
    """Return the component lists an update replaces (None keeps a list)."""
    return PluginComponents(
        skills=(
            [s.model_dump() for s in payload.skills]
            if payload.skills is not None
            else None
        ),
        mcp_servers=(
            [m.model_dump() for m in payload.mcp_servers]
            if payload.mcp_servers is not None
            else None
        ),
        credential_requirements=(
            [r.model_dump() for r in payload.credential_requirements]
            if payload.credential_requirements is not None
            else None
        ),
    )


@plugin_router.patch(
    "/{plugin_id}/",
    response={
        200: PluginOut,
        400: ErrorOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Update a plugin",
)
def update_plugin(
    request: HttpRequest, plugin_id: uuid.UUID, payload: PluginUpdateIn
) -> Answer[PluginOut]:
    """Replace metadata and/or full component lists.

    Owners change personal plugins, admins organization plugins; built-in
    plugins are read-only.
    """
    refusal = _write_scopes_missing(request, payload.credential_requirements)
    if refusal is not None:
        return refusal
    editor = _editor(request)
    changes = PluginChanges(
        name=payload.name,
        slug=payload.slug,
        description=payload.description,
        enabled=payload.enabled,
        published=payload.published,
    )
    return _guarded(
        lambda: Status(
            200,
            _plugin_to_out(
                PluginService().update_plugin(
                    plugin_id, editor, changes, _components(payload)
                )
            ),
        )
    )


@plugin_router.delete(
    "/{plugin_id}/",
    response={204: None, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Delete a plugin",
)
def delete_plugin(request: HttpRequest, plugin_id: uuid.UUID) -> Answer[None]:
    """Delete a personal (owner) or organization (admin) plugin."""
    if not check_api_key_permission(request, APIKeyPermission.PLUGINS_WRITE):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    editor = _editor(request)

    def delete() -> Status[None]:
        PluginService().delete_plugin(
            plugin_id, org_id=editor.org_id, user=editor.user, admin=editor.admin
        )
        return Status(204, None)

    return _guarded(delete)


@plugin_router.post(
    "/{plugin_id}/activation/",
    response={
        200: PluginOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Release a plugin for the organization",
)
def toggle_plugin_activation(
    request: HttpRequest, plugin_id: uuid.UUID, payload: PluginActivationIn
) -> Answer[PluginOut]:
    """Release or withdraw a built-in/organization plugin (admin only).

    Enabling requires an enabled+published definition (409
    ``plugin_not_available`` otherwise); disabling always succeeds.
    """
    if not check_api_key_permission(request, APIKeyPermission.PLUGINS_WRITE):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    editor = _editor(request)
    if not editor.admin:
        return Status(403, ErrorOut(detail="Admin role required", code="forbidden"))
    return _guarded(
        lambda: Status(
            200,
            _plugin_to_out(
                PluginService().set_org_activation(
                    plugin_id,
                    org_id=editor.org_id,
                    user=editor.user,
                    active=payload.active,
                )
            ),
        )
    )


# ===========================================================================
# Skill Router — /api/v1/skills/
# ===========================================================================

skill_router = Router(tags=["skills"])


@skill_router.get(
    "/",
    response={200: list[SkillOut], 403: ErrorOut},
    summary="List selectable skills",
)
def list_skills(request: HttpRequest) -> Answer[list[SkillOut]]:
    """Return the skills of the plugins the user can use, by plugin name.

    Skills are edited as part of their plugin (``/api/v1/plugins/``).
    """
    if not check_api_key_permission(request, APIKeyPermission.SKILLS_READ):
        return api_key_permission_denied(APIKeyPermission.SKILLS_READ.value)
    editor = _editor(request)
    return Status(
        200,
        [
            SkillOut(
                id=skill.id,
                name=skill.name,
                description=skill.description,
                plugin_id=skill.plugin_id,
                plugin_name=skill.plugin.name,
                scope=skill.plugin.scope,
            )
            for skill in PluginSkillService().list_usable(
                user_id=editor.user.id, organization_id=editor.org_id
            )
        ],
    )

"""REST API endpoints for the plugins app.

``/api/v1/plugins/`` manages plugins, the organization's core capabilities,
searches the MCP Registry and serves plugin icons; ``/api/v1/skills/`` lists
the skills of those plugins that the user can select for chats and scheduled
tasks.

Thin adapter layer — validates input, delegates to the services, and
formats responses. No business logic or direct ORM access here. The
workspace-scoped plugin listing lives with the other workspace routers in
``apps.runners.api.workspaces``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from typing import TypeVar

from django.http import HttpRequest, HttpResponse
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.organizations.services.organizations import OrganizationService
from apps.plugins.schemas import (
    CorePluginIn,
    CorePluginOut,
    PluginActivationIn,
    PluginCreateIn,
    PluginCredentialRequirementIn,
    PluginImportIn,
    PluginImportOut,
    PluginOut,
    PluginPayload,
    PluginSettingOut,
    PluginUpdateIn,
    RegistryImportIn,
    RegistryImportOut,
    RegistryServerOut,
    SkillBlobIn,
    SkillBlobOut,
    SkillImportIn,
    SkillImportOut,
    SkillOut,
    SkillZipImportIn,
)
from apps.plugins.services import registry
from apps.plugins.services.icons import icon_url, stored_icon
from apps.plugins.services.plugin_parts import PluginSetup
from apps.plugins.services.plugins import (
    PluginChanges,
    PluginComponents,
    PluginDraft,
    PluginEditor,
    PluginPermissionError,
    PluginService,
    PluginSource,
)
from apps.plugins.services.registry_servers import RegistryEntryError
from apps.plugins.services.skill_imports import SkillImportError
from apps.plugins.services.skill_store import SkillStoreService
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


def _admin(
    request: HttpRequest, permission: APIKeyPermission
) -> PluginEditor | Status[ErrorOut] | Status[dict[str, str]]:
    """Return the caller if the key has *permission* and they are an admin."""
    if not check_api_key_permission(request, permission):
        return api_key_permission_denied(permission.value)
    editor = _editor(request)
    if not editor.admin:
        return Status(403, ErrorOut(detail="Admin role required", code="forbidden"))
    return editor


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


def _source(payload: PluginCreateIn | PluginUpdateIn, icon: str | None) -> PluginSource:
    """Return where a plugin came from (None fields keep what is stored)."""
    return PluginSource(
        icon=icon,
        registry_name=payload.registry_name,
        registry_version=payload.registry_version,
        website_url=payload.website_url,
        repository_url=payload.repository_url,
    )


def _setup(payload: PluginCreateIn | PluginUpdateIn) -> PluginSetup:
    """Return the setup scripts sent (None fields keep what is stored)."""
    return PluginSetup(
        linux=payload.setup_script_linux,
        windows=payload.setup_script_windows,
        timeout_seconds=payload.setup_timeout_seconds,
    )


def _plugin_to_out(payload: PluginPayload) -> PluginOut:
    """Map a serialized plugin to its output schema (validated like input)."""
    return PluginOut.model_validate(payload)


#: Icons are public and immutable: their URL is their content hash. The
#: policy keeps an SVG opened directly from running anything.
_ICON_HEADERS = {
    "Cache-Control": "public, max-age=31536000, immutable",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "cross-origin",
}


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
    """Return catalog, organization and the caller's personal plugins.

    Members get only catalog and organization plugins released for the
    organization, without their MCP server configuration. Core capabilities
    are not plugins to choose; admins manage them under ``core/``.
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
                        category=payload.category,
                        source=_source(payload, payload.icon or ""),
                        setup=_setup(payload),
                    ),
                    PluginComponents(
                        skills=[s.model_dump() for s in payload.skills],
                        mcp_servers=[m.model_dump() for m in payload.mcp_servers],
                        credential_requirements=[
                            r.model_dump() for r in payload.credential_requirements
                        ],
                        settings=[item.model_dump() for item in payload.settings],
                    ),
                )
            ),
        ),
        not_found=400,
    )


# Fixed paths come before ``/{plugin_id}/``, which would match them first.


@plugin_router.get(
    "/core/",
    response={200: list[CorePluginOut], 403: ErrorOut},
    summary="List the organization's core capabilities",
)
def list_core_plugins(request: HttpRequest) -> Answer[list[CorePluginOut]]:
    """Return Computer Use, Apps & co. and whether they are on (admin only).

    Core capabilities are on in every workspace unless switched off here.
    """
    editor = _admin(request, APIKeyPermission.PLUGINS_READ)
    if isinstance(editor, Status):
        return editor
    return Status(200, PluginService().list_core(org_id=editor.org_id))


@plugin_router.put(
    "/core/{plugin_id}/",
    response={200: CorePluginOut, 403: ErrorOut, 404: ErrorOut},
    summary="Switch a core capability on or off",
)
def set_core_plugin(
    request: HttpRequest, plugin_id: uuid.UUID, payload: CorePluginIn
) -> Answer[CorePluginOut]:
    """Switch a core capability on or off for every workspace (admin only)."""
    editor = _admin(request, APIKeyPermission.PLUGINS_WRITE)
    if isinstance(editor, Status):
        return editor
    return _guarded(
        lambda: Status(
            200,
            PluginService().set_core_enabled(
                plugin_id,
                org_id=editor.org_id,
                user=editor.user,
                enabled=payload.enabled,
            ),
        )
    )


@plugin_router.get(
    "/icons/{sha256}/",
    auth=None,
    response={404: ErrorOut},
    summary="Download a plugin icon",
)
def plugin_icon(request: HttpRequest, sha256: str) -> HttpResponse | Status[ErrorOut]:
    """Serve a sanitized plugin icon by its content hash (public, cacheable)."""
    del request  # Ninja passes the request positionally; the hash is enough.
    icon = stored_icon(sha256)
    if icon is None:
        return Status(404, ErrorOut(detail="Icon not found", code="not_found"))
    response = HttpResponse(bytes(icon.data), content_type=icon.content_type)
    for header, value in _ICON_HEADERS.items():
        response[header] = value
    response["ETag"] = f'"{icon.sha256}"'
    return response


@plugin_router.get(
    "/registry/",
    response={200: list[RegistryServerOut], 403: ErrorOut, 502: ErrorOut},
    summary="Search the MCP Registry",
)
def search_registry(
    request: HttpRequest, search: str = ""
) -> Answer[list[RegistryServerOut]]:
    """Search the official MCP Registry (third-party entries, not reviewed)."""
    if not check_api_key_permission(request, APIKeyPermission.PLUGINS_READ):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_READ.value)
    _editor(request)
    if len(search.strip()) < 2:
        return Status(200, [])
    try:
        servers = registry.search(search)
    except registry.RegistryUnavailableError as exc:
        return Status(502, ErrorOut(detail=str(exc), code="registry_unavailable"))
    integrations = registry.catalog_integrations()
    return Status(
        200,
        [
            RegistryServerOut(
                name=server.name,
                version=server.version,
                title=server.display_title,
                description=server.description,
                website_url=server.website_url,
                repository_url=server.repository_url,
                remote=bool(server.remotes),
                integration_id=integrations.get(server.name),
            )
            for server in servers
        ],
    )


@plugin_router.post(
    "/registry/import/",
    response={200: RegistryImportOut, 400: ErrorOut, 403: ErrorOut, 502: ErrorOut},
    summary="Fill the plugin editor from an MCP Registry entry",
)
def import_registry_server(
    request: HttpRequest, payload: RegistryImportIn
) -> Answer[RegistryImportOut]:
    """Return editor values for a registry entry and store its icon.

    Nothing else is saved: a person reviews the plugin before creating it.
    """
    if not check_api_key_permission(request, APIKeyPermission.PLUGINS_WRITE):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    editor = _editor(request)
    try:
        draft = registry.import_draft(payload.name, payload.version)
    except registry.RegistryUnavailableError as exc:
        return Status(502, ErrorOut(detail=str(exc), code="registry_unavailable"))
    except RegistryEntryError as exc:
        return Status(400, ErrorOut(detail=str(exc), code="validation_error"))
    server, icon = draft.server, draft.icon
    return Status(
        200,
        RegistryImportOut(
            name=server.display_title,
            description=server.description,
            registry_name=server.name,
            registry_version=server.version,
            website_url=server.website_url,
            repository_url=server.repository_url,
            icon=icon.sha256 if icon else None,
            icon_url=icon_url(icon.sha256) if icon else None,
            mcp_config=draft.config,
            settings=[
                PluginSettingOut(
                    key=setting.key,
                    label=setting.label,
                    description=setting.description,
                    required=setting.required,
                    default=setting.default,
                )
                for setting in draft.settings
            ],
            auth=draft.auth,
            oauth_service_id=(
                registry.matching_oauth_service(
                    draft.choice.url, org_id=editor.org_id, user=editor.user
                )
                if draft.auth == "oauth"
                else None
            ),
        ),
    )


@plugin_router.post(
    "/skills/files/",
    response={201: SkillBlobOut, 400: ErrorOut, 403: ErrorOut},
    summary="Store a skill file",
)
def upload_skill_file(
    request: HttpRequest, payload: SkillBlobIn
) -> Answer[SkillBlobOut]:
    """Store the bytes of a skill file; save it with a plugin by its hash."""
    if not check_api_key_permission(request, APIKeyPermission.PLUGINS_WRITE):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    _editor(request)
    try:
        stored = SkillStoreService().upload(payload.content_base64)
    except SkillImportError as exc:
        return Status(400, ErrorOut(detail=str(exc), code="validation_error"))
    return Status(201, SkillBlobOut(sha256=stored["sha256"], size=stored["size"]))


def _skill_import(
    request: HttpRequest,
    run: Callable[[SkillStoreService], tuple[Sequence[object], list[str]]],
) -> Answer[SkillImportOut]:
    if not check_api_key_permission(request, APIKeyPermission.PLUGINS_WRITE):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    _editor(request)
    try:
        drafts, notices = run(SkillStoreService())
    except SkillImportError as exc:
        return Status(400, ErrorOut(detail=str(exc), code="import_failed"))
    return Status(
        200,
        SkillImportOut.model_validate({"skills": list(drafts), "notices": notices}),
    )


@plugin_router.post(
    "/skills/import/",
    response={200: SkillImportOut, 400: ErrorOut, 403: ErrorOut},
    summary="Import skills from GitHub or skills.sh",
)
def import_skills(
    request: HttpRequest, payload: SkillImportIn
) -> Answer[SkillImportOut]:
    """Read skill folders from a public GitHub repository (pinned commit).

    Nothing is saved but the files: the editor shows the skills, marked as
    not reviewed by OpenCuria, and saves them with the plugin.
    """
    return _skill_import(
        request,
        lambda store: store.import_git(payload.source),
    )


@plugin_router.post(
    "/skills/import/zip/",
    response={200: SkillImportOut, 400: ErrorOut, 403: ErrorOut},
    summary="Import skills from a ZIP archive",
)
def import_skills_zip(
    request: HttpRequest, payload: SkillZipImportIn
) -> Answer[SkillImportOut]:
    """Read the skill folders of an uploaded ZIP archive."""
    return _skill_import(
        request,
        lambda store: store.import_zip(payload.content_base64),
    )


@plugin_router.post(
    "/import/",
    response={200: PluginImportOut, 400: ErrorOut, 403: ErrorOut},
    summary="Fill the plugin editor from a Claude Code plugin",
)
def import_plugin(
    request: HttpRequest, payload: PluginImportIn
) -> Answer[PluginImportOut]:
    """Convert a Claude Code plugin on GitHub into editor values.

    Skills, commands (as skills), MCP servers, user config (as settings) and
    ``bin/`` (as setup) are taken over; ``notices`` name what was left out.
    """
    if not check_api_key_permission(request, APIKeyPermission.PLUGINS_WRITE):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    _editor(request)
    try:
        draft = SkillStoreService().import_plugin(payload.source)
    except SkillImportError as exc:
        return Status(400, ErrorOut(detail=str(exc), code="import_failed"))
    return Status(200, PluginImportOut.model_validate(draft))


@plugin_router.get(
    "/{plugin_id}/skills/{skill_id}/file/",
    response={403: ErrorOut, 404: ErrorOut},
    summary="Download a file of a skill",
)
def skill_file(
    request: HttpRequest, plugin_id: uuid.UUID, skill_id: uuid.UUID, path: str
) -> HttpResponse | Status[ErrorOut] | Status[dict[str, str]]:
    """Return one supporting file of a skill as an attachment."""
    if not check_api_key_permission(request, APIKeyPermission.PLUGINS_READ):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_READ.value)
    editor = _editor(request)
    try:
        data = SkillStoreService.read_file(editor, plugin_id, skill_id, path)
    except NotFoundError as exc:
        return error_status(404, exc)
    response = HttpResponse(data, content_type="application/octet-stream")
    response["Content-Disposition"] = "attachment"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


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
        settings=(
            [item.model_dump() for item in payload.settings]
            if payload.settings is not None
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
        category=payload.category,
        source=_source(payload, payload.icon),
        setup=_setup(payload),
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
    """Release or withdraw a catalog or organization plugin (admin only).

    Enabling requires an enabled+published definition (409
    ``plugin_not_available`` otherwise); disabling always succeeds.
    """
    editor = _admin(request, APIKeyPermission.PLUGINS_WRITE)
    if isinstance(editor, Status):
        return editor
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

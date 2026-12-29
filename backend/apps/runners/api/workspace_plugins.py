"""Plugins inside one workspace: their setup state and their setting values.

Only the workspace owner sees and changes these: the owner's plugins stay
hidden from members who use a shared workspace.
"""

from __future__ import annotations

import uuid

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.plugins.services.setups import SetupStatus
from apps.plugins.services.workspace_settings import (
    WorkspacePluginSettings,
    WorkspaceSettingsService,
)
from apps.runners.exceptions import WorkspaceOwnerRequiredError
from apps.runners.models.workspaces import Workspace
from apps.runners.schemas.workspaces import (
    WorkspacePluginSettingsIn,
    WorkspacePluginSettingsOut,
    WorkspacePluginSetupOut,
)
from apps.runners.services.workspace_plugin_runtime import WorkspacePluginRuntimeService
from common.api_errors import api_key_permission_denied
from common.exceptions import NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut
from common.workspace_sharing import WorkspaceAccess

from .common import Answer, get_workspace_with, service_error, validation_error

workspace_plugin_router = Router(tags=["workspaces"])


def _owned(request: HttpRequest, workspace_id: uuid.UUID) -> Workspace:
    """Return a workspace of the active org the caller owns."""
    workspace = get_workspace_with(
        request, get_organization_id(request), workspace_id, WorkspaceAccess.MANAGE
    )
    if workspace.created_by_id != authenticated_user(request).id:
        raise WorkspaceOwnerRequiredError
    return workspace


def _setup_out(status: SetupStatus) -> WorkspacePluginSetupOut:
    return WorkspacePluginSetupOut(
        plugin_id=status.plugin_id,
        plugin_name=status.plugin_name,
        icon_url=status.icon_url,
        status=status.status,
        current=status.current,
        log=status.log,
        exit_code=status.exit_code,
        started_at=status.started_at,
        finished_at=status.finished_at,
    )


def _setups(workspace: Workspace) -> list[WorkspacePluginSetupOut]:
    statuses = WorkspacePluginRuntimeService().setup_status(
        workspace, workspace.organization_id
    )
    return [_setup_out(status) for status in statuses]


@workspace_plugin_router.get(
    "/{workspace_id}/plugin-setups/",
    response={200: list[WorkspacePluginSetupOut], 403: ErrorOut, 404: ErrorOut},
    summary="List plugin setups of a workspace",
)
def list_plugin_setups(
    request: HttpRequest, workspace_id: uuid.UUID
) -> Answer[list[WorkspacePluginSetupOut]]:
    """Return the setup state of every enabled plugin that installs software."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_READ.value)
    try:
        return Status(200, _setups(_owned(request, workspace_id)))
    except (NotFoundError, WorkspaceOwnerRequiredError) as exc:
        return service_error(exc)


@workspace_plugin_router.post(
    "/{workspace_id}/plugin-setups/{plugin_id}/run/",
    response={202: list[WorkspacePluginSetupOut], 403: ErrorOut, 404: ErrorOut},
    summary="Set up a plugin in a workspace again",
)
async def rerun_plugin_setup(
    request: HttpRequest, workspace_id: uuid.UUID, plugin_id: uuid.UUID
) -> Answer[list[WorkspacePluginSetupOut]]:
    """Run a plugin's setup script again (it runs in the background)."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_UPDATE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_UPDATE.value)

    def rerun() -> list[WorkspacePluginSetupOut]:
        workspace = _owned(request, workspace_id)
        WorkspacePluginRuntimeService().rerun_setup(
            workspace, workspace.organization_id, plugin_id
        )
        return _setups(workspace)

    try:
        return Status(202, await sync_to_async(rerun)())
    except (NotFoundError, WorkspaceOwnerRequiredError) as exc:
        return service_error(exc)


def _settings_out(item: WorkspacePluginSettings) -> WorkspacePluginSettingsOut:
    return WorkspacePluginSettingsOut.model_validate(item)


@workspace_plugin_router.get(
    "/{workspace_id}/plugin-settings/",
    response={200: list[WorkspacePluginSettingsOut], 403: ErrorOut, 404: ErrorOut},
    summary="List the plugin settings of a workspace",
)
def list_plugin_settings(
    request: HttpRequest, workspace_id: uuid.UUID
) -> Answer[list[WorkspacePluginSettingsOut]]:
    """Return the settings of every enabled plugin that has some, with values."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_READ.value)
    try:
        workspace = _owned(request, workspace_id)
    except (NotFoundError, WorkspaceOwnerRequiredError) as exc:
        return service_error(exc)
    items = WorkspaceSettingsService().list(workspace.id)
    return Status(200, [_settings_out(item) for item in items])


@workspace_plugin_router.put(
    "/{workspace_id}/plugin-settings/{plugin_id}/",
    response={
        200: WorkspacePluginSettingsOut,
        400: ErrorOut,
        403: ErrorOut,
        404: ErrorOut,
    },
    summary="Set the plugin settings of a workspace",
)
def update_plugin_settings(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    plugin_id: uuid.UUID,
    payload: WorkspacePluginSettingsIn,
) -> Answer[WorkspacePluginSettingsOut]:
    """Store the setting values of a plugin enabled in the workspace."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_UPDATE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_UPDATE.value)
    try:
        workspace = _owned(request, workspace_id)
        item = WorkspaceSettingsService().update(
            workspace.id, plugin_id, payload.values
        )
    except (NotFoundError, WorkspaceOwnerRequiredError) as exc:
        return service_error(exc)
    except ValueError as exc:
        return validation_error(exc)
    return Status(200, _settings_out(item))

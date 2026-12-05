"""REST endpoints for organization-wide harness settings and recent models."""

from __future__ import annotations

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.presenters import computer_use_config_to_out, provider_config_to_out
from apps.harness.schemas import (
    AgentConfigOut,
    AgentConfigSaveIn,
    ComputerUseConfigIn,
    ComputerUseConfigOut,
    ProviderConfigIn,
    ProviderConfigOut,
    RecentModelOut,
    RecentModelSaveIn,
    SubagentConfigIn,
    SubagentConfigOut,
)
from apps.organizations.services import OrganizationService
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, NotFoundError
from common.request_context import get_organization_id

from . import common

settings_router = Router(tags=["harness"])


def _agent_config_to_out(row: dict) -> AgentConfigOut:
    """Map an AgentConfigService row to AgentConfigOut."""
    return AgentConfigOut(
        agent=row["agent"],
        mode=row["mode"],
        description=row["description"],
        model=row.get("model") or "",
        effort=row.get("effort") or "",
        inherit_model=bool(row.get("inherit_model", False)),
        effort_strategy=row.get("effort_strategy") or "fixed",
    )


def _recent_model_to_out(row) -> RecentModelOut:
    """Map a RecentModel ORM row to its response schema."""
    return RecentModelOut(
        model=row.model or "",
        effort=row.effort or "",
        harness_id=row.harness_id,
        mode=row.mode,
        last_used_at=row.last_used_at,
    )


@settings_router.get(
    "/recent-models/",
    response={200: list[RecentModelOut], 401: dict, 403: dict, 404: dict},
    summary="List recently used composer models",
)
def list_recent_models(request: HttpRequest):
    """Return the user's recent models (newest first, capped server-side)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    try:
        org_id = get_organization_id(request)
        OrganizationService().require_membership(request.user, org_id)
        from apps.harness.agent_settings.service import RecentModelService

        rows = RecentModelService().list_for_user(
            org_id, authenticated_user(request).id
        )
        return Status(200, [_recent_model_to_out(row) for row in rows])
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@settings_router.put(
    "/recent-models/",
    response={200: RecentModelOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Record a used composer model",
)
def save_recent_model(request: HttpRequest, payload: RecentModelSaveIn):
    """Upsert one recent-model row (LRU); called after a successful send."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    try:
        org_id = get_organization_id(request)
        OrganizationService().require_membership(request.user, org_id)
        from apps.harness.agent_settings.service import RecentModelService
        from apps.harness.repositories.agent_settings import RecentModelUse

        model_id = (payload.model or "").strip()
        if not model_id:
            return Status(
                400, {"detail": "model is required", "code": "validation_error"}
            )
        row = RecentModelService().record_usage(
            org_id,
            authenticated_user(request).id,
            RecentModelUse(
                model=model_id,
                effort=(payload.effort or "").strip(),
                harness_id=payload.harness_id,
                mode=payload.mode,
            ),
        )
        if row is None:
            return Status(
                400, {"detail": "model is required", "code": "validation_error"}
            )
        return Status(200, _recent_model_to_out(row))
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@settings_router.get(
    "/agent-configs/",
    response={200: list[AgentConfigOut], 401: dict, 403: dict, 404: dict},
    summary="List per-agent model/effort configs",
)
def list_org_agent_configs(request: HttpRequest):
    """Return one row per configurable agent (defaults when unstored)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    try:
        org_id = get_organization_id(request)
        OrganizationService().require_membership(request.user, org_id)
        from apps.harness.agent_settings.service import AgentConfigService

        rows = AgentConfigService().list_configs(org_id)
        return Status(200, [_agent_config_to_out(row) for row in rows])
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@settings_router.put(
    "/agent-configs/",
    response={200: list[AgentConfigOut], 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Save (bulk upsert) per-agent model/effort configs",
)
def save_org_agent_configs(request: HttpRequest, payload: AgentConfigSaveIn):
    """Validate and upsert per-agent configs (organization admins only)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    try:
        org_id = get_organization_id(request)
        if denied := common.org_admin_denied(request, org_id):
            return denied
        from apps.harness.agent_settings.service import (
            AgentConfigInput,
            AgentConfigService,
        )

        rows = AgentConfigService().save_configs(
            org_id,
            [
                AgentConfigInput(
                    agent=item.agent,
                    model=item.model,
                    effort=item.effort,
                    inherit_model=item.inherit_model,
                    effort_strategy=item.effort_strategy,
                )
                for item in payload.configs
            ],
        )
        return Status(200, [_agent_config_to_out(row) for row in rows])
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@settings_router.get(
    "/subagent-config/",
    response={200: SubagentConfigOut, 401: dict, 403: dict, 404: dict},
    summary="Get the org-wide subagent depth config",
)
def get_org_subagent_config(request: HttpRequest):
    """Return the org subagent config (defaults when unstored)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    try:
        org_id = get_organization_id(request)
        OrganizationService().require_membership(request.user, org_id)
        from apps.harness.agent_settings.service import SubagentConfigService

        return Status(
            200, SubagentConfigOut(**SubagentConfigService().get_or_default(org_id))
        )
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@settings_router.put(
    "/subagent-config/",
    response={200: SubagentConfigOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Save (upsert) the org-wide subagent depth config",
)
def save_org_subagent_config(request: HttpRequest, payload: SubagentConfigIn):
    """Validate and upsert the org subagent config (organization admins only)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    try:
        org_id = get_organization_id(request)
        if denied := common.org_admin_denied(request, org_id):
            return denied
        from apps.harness.agent_settings.service import SubagentConfigService

        return Status(
            200,
            SubagentConfigOut(
                **SubagentConfigService().save_config(org_id, payload.max_depth)
            ),
        )
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@settings_router.get(
    "/computer-use-config/",
    response={200: ComputerUseConfigOut, 401: dict, 403: dict, 404: dict},
    summary="Get the org-wide computer-use runtime config",
)
def get_org_computer_use_config(request: HttpRequest):
    """Return the org computer-use config (defaults when unstored)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    try:
        org_id = get_organization_id(request)
        OrganizationService().require_membership(request.user, org_id)
        from apps.harness.agent_settings.service import ComputerUseConfigService

        return Status(
            200,
            computer_use_config_to_out(
                ComputerUseConfigService().get_or_default(org_id)
            ),
        )
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@settings_router.put(
    "/computer-use-config/",
    response={200: ComputerUseConfigOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Save (upsert) the org-wide computer-use runtime config",
)
def save_org_computer_use_config(request: HttpRequest, payload: ComputerUseConfigIn):
    """Validate and upsert the org computer-use config (organization admins only)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    try:
        org_id = get_organization_id(request)
        if denied := common.org_admin_denied(request, org_id):
            return denied
        from apps.harness.agent_settings.service import ComputerUseConfigService

        # Partial payloads merge: only explicitly sent fields are updated.
        row = ComputerUseConfigService().save_config(
            org_id, payload.model_dump(exclude_unset=True)
        )
        return Status(200, computer_use_config_to_out(row))
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@settings_router.get(
    "/provider-config/",
    response={200: ProviderConfigOut, 401: dict, 403: dict, 404: dict},
    summary="Get the org-wide helper-model defaults",
)
def get_org_provider_config(request: HttpRequest):
    """Return the organization's helper-model and voice defaults."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    try:
        org_id = get_organization_id(request)
        OrganizationService().require_membership(request.user, org_id)
        from apps.harness.agent_settings.service import ProviderConfigService

        return Status(
            200, provider_config_to_out(ProviderConfigService().find_config(org_id))
        )
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@settings_router.put(
    "/provider-config/",
    response={200: ProviderConfigOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Save the org-wide helper-model defaults",
)
def save_org_provider_config(request: HttpRequest, payload: ProviderConfigIn):
    """Save helper-model and voice defaults (organization admins only).

    Agent models belong to AgentConfig.
    """
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    try:
        org_id = get_organization_id(request)
        if denied := common.org_admin_denied(request, org_id):
            return denied
        from apps.harness.agent_settings.service import ProviderConfigService

        config = ProviderConfigService().save_config(
            organization_id=org_id, **payload.model_dump()
        )
        return Status(200, provider_config_to_out(config))
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})

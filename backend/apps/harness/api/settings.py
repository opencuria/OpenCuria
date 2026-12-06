"""REST endpoints for organization-wide harness settings and recent models."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Literal, TypeVar

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.agent_settings.service import (
    AgentConfigInput,
    AgentConfigRow,
    AgentConfigService,
    ComputerUseConfigService,
    ProviderConfigService,
    RecentModelService,
    SubagentConfigService,
)
from apps.harness.contracts.agent_settings import RecentModelUse
from apps.harness.models.agent_settings import AgentEffortStrategy, RecentModel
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
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, NotFoundError
from common.request_context import get_organization_id

from . import common
from .common import Answer, ErrorBody

settings_router = Router(tags=["harness"])

_Body = TypeVar("_Body")

_READ = APIKeyPermission.HARNESS_READ
_RUN = APIKeyPermission.HARNESS_RUN

#: Errors settings reads (401, 404) and writes (also 400) answer.
_READ_ERRORS = (AuthenticationError, NotFoundError)
_WRITE_ERRORS = (AuthenticationError, NotFoundError, ValueError, KeyError)

_MODEL_REQUIRED: ErrorBody = {"detail": "model is required", "code": "validation_error"}


def _member_read(
    request: HttpRequest, read: Callable[[common.Member], _Body]
) -> Answer[_Body]:
    """Answer a read of the caller's organization settings (members)."""
    try:
        return Status(200, read(common.member(request)))
    except _READ_ERRORS as exc:
        return common.error_answer(exc, auth_status=401)


def _admin_write(
    request: HttpRequest, write: Callable[[uuid.UUID], _Body]
) -> Answer[_Body]:
    """Answer a change of organization-wide settings (admins only)."""
    try:
        org_id = get_organization_id(request)
        if denied := common.org_admin_denied(request, org_id):
            return denied
        return Status(200, write(org_id))
    except _WRITE_ERRORS as exc:
        return common.error_answer(exc, auth_status=401)


def _agent_mode(mode: str) -> Literal["primary", "subagent"]:
    """Return a configurable agent's mode (the response's value set)."""
    if mode == "primary":
        return "primary"
    if mode == "subagent":
        return "subagent"
    raise ValueError(f"Unknown agent mode '{mode}'")


def _agent_config_to_out(row: AgentConfigRow) -> AgentConfigOut:
    """Map an AgentConfigService row to AgentConfigOut."""
    return AgentConfigOut(
        agent=row["agent"],
        mode=_agent_mode(row["mode"]),
        description=row["description"],
        model=row.get("model") or "",
        effort=row.get("effort") or "",
        inherit_model=bool(row.get("inherit_model", False)),
        effort_strategy=AgentEffortStrategy(row.get("effort_strategy") or "fixed"),
    )


def _recent_model_to_out(row: RecentModel) -> RecentModelOut:
    """Map a RecentModel ORM row to its response schema."""
    return RecentModelOut.model_validate(
        {
            "model": row.model or "",
            "effort": row.effort or "",
            "harness_id": row.harness_id,
            "mode": row.mode,
            "last_used_at": row.last_used_at,
        }
    )


@settings_router.get(
    "/recent-models/",
    response={200: list[RecentModelOut], 401: dict, 403: dict, 404: dict},
    summary="List recently used composer models",
)
def list_recent_models(request: HttpRequest) -> Answer[list[RecentModelOut]]:
    """Return the user's recent models (newest first, capped server-side)."""
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)

    def read(caller: common.Member) -> list[RecentModelOut]:
        rows = RecentModelService().list_for_user(caller.org_id, caller.user.id)
        return [_recent_model_to_out(row) for row in rows]

    return _member_read(request, read)


def _record_recent_model(
    caller: common.Member, payload: RecentModelSaveIn
) -> Answer[RecentModelOut]:
    """Record one used model (400 without a model)."""
    model_id = (payload.model or "").strip()
    if not model_id:
        return Status(400, _MODEL_REQUIRED)
    row = RecentModelService().record_usage(
        caller.org_id,
        caller.user.id,
        RecentModelUse(
            model=model_id,
            effort=(payload.effort or "").strip(),
            harness_id=payload.harness_id,
            mode=payload.mode,
        ),
    )
    if row is None:
        return Status(400, _MODEL_REQUIRED)
    return Status(200, _recent_model_to_out(row))


@settings_router.put(
    "/recent-models/",
    response={200: RecentModelOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Record a used composer model",
)
def save_recent_model(
    request: HttpRequest, payload: RecentModelSaveIn
) -> Answer[RecentModelOut]:
    """Upsert one recent-model row (LRU); called after a successful send."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)
    try:
        return _record_recent_model(common.member(request), payload)
    except _WRITE_ERRORS as exc:
        return common.error_answer(exc, auth_status=401)


@settings_router.get(
    "/agent-configs/",
    response={200: list[AgentConfigOut], 401: dict, 403: dict, 404: dict},
    summary="List per-agent model/effort configs",
)
def list_org_agent_configs(request: HttpRequest) -> Answer[list[AgentConfigOut]]:
    """Return one row per configurable agent (defaults when unstored)."""
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)

    def read(caller: common.Member) -> list[AgentConfigOut]:
        rows = AgentConfigService().list_configs(caller.org_id)
        return [_agent_config_to_out(row) for row in rows]

    return _member_read(request, read)


@settings_router.put(
    "/agent-configs/",
    response={200: list[AgentConfigOut], 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Save (bulk upsert) per-agent model/effort configs",
)
def save_org_agent_configs(
    request: HttpRequest, payload: AgentConfigSaveIn
) -> Answer[list[AgentConfigOut]]:
    """Validate and upsert per-agent configs (organization admins only)."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)

    def write(org_id: uuid.UUID) -> list[AgentConfigOut]:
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
        return [_agent_config_to_out(row) for row in rows]

    return _admin_write(request, write)


@settings_router.get(
    "/subagent-config/",
    response={200: SubagentConfigOut, 401: dict, 403: dict, 404: dict},
    summary="Get the org-wide subagent depth config",
)
def get_org_subagent_config(request: HttpRequest) -> Answer[SubagentConfigOut]:
    """Return the org subagent config (defaults when unstored)."""
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)

    def read(caller: common.Member) -> SubagentConfigOut:
        return SubagentConfigOut(
            **SubagentConfigService().get_or_default(caller.org_id)
        )

    return _member_read(request, read)


@settings_router.put(
    "/subagent-config/",
    response={200: SubagentConfigOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Save (upsert) the org-wide subagent depth config",
)
def save_org_subagent_config(
    request: HttpRequest, payload: SubagentConfigIn
) -> Answer[SubagentConfigOut]:
    """Validate and upsert the org subagent config (organization admins only)."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)

    def write(org_id: uuid.UUID) -> SubagentConfigOut:
        settings = SubagentConfigService().save_config(org_id, payload.max_depth)
        return SubagentConfigOut(**settings)

    return _admin_write(request, write)


@settings_router.get(
    "/computer-use-config/",
    response={200: ComputerUseConfigOut, 401: dict, 403: dict, 404: dict},
    summary="Get the org-wide computer-use runtime config",
)
def get_org_computer_use_config(
    request: HttpRequest,
) -> Answer[ComputerUseConfigOut]:
    """Return the org computer-use config (defaults when unstored)."""
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)

    def read(caller: common.Member) -> ComputerUseConfigOut:
        settings = ComputerUseConfigService().get_or_default(caller.org_id)
        return computer_use_config_to_out(settings)

    return _member_read(request, read)


@settings_router.put(
    "/computer-use-config/",
    response={200: ComputerUseConfigOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Save (upsert) the org-wide computer-use runtime config",
)
def save_org_computer_use_config(
    request: HttpRequest, payload: ComputerUseConfigIn
) -> Answer[ComputerUseConfigOut]:
    """Validate and upsert the org computer-use config (organization admins only)."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)

    def write(org_id: uuid.UUID) -> ComputerUseConfigOut:
        # Partial payloads merge: only explicitly sent fields are updated.
        row = ComputerUseConfigService().save_config(
            org_id, payload.model_dump(exclude_unset=True)
        )
        return computer_use_config_to_out(row)

    return _admin_write(request, write)


@settings_router.get(
    "/provider-config/",
    response={200: ProviderConfigOut, 401: dict, 403: dict, 404: dict},
    summary="Get the org-wide helper-model defaults",
)
def get_org_provider_config(request: HttpRequest) -> Answer[ProviderConfigOut]:
    """Return the organization's helper-model and voice defaults."""
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)

    def read(caller: common.Member) -> ProviderConfigOut:
        return provider_config_to_out(
            ProviderConfigService().find_config(caller.org_id)
        )

    return _member_read(request, read)


@settings_router.put(
    "/provider-config/",
    response={200: ProviderConfigOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Save the org-wide helper-model defaults",
)
def save_org_provider_config(
    request: HttpRequest, payload: ProviderConfigIn
) -> Answer[ProviderConfigOut]:
    """Save helper-model and voice defaults (organization admins only).

    Agent models belong to AgentConfig.
    """
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)

    def write(org_id: uuid.UUID) -> ProviderConfigOut:
        config = ProviderConfigService().save_config(
            organization_id=org_id, **payload.model_dump()
        )
        return provider_config_to_out(config)

    return _admin_write(request, write)
